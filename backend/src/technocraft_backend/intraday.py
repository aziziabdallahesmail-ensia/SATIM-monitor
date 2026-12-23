"""Provisional merchant-day scores from published payments and time-matched history."""

import logging
import signal
import threading
from collections import defaultdict
from datetime import UTC, datetime, timedelta
from statistics import mean, variance
from uuid import uuid4
from zoneinfo import ZoneInfo

from psycopg.types.json import Jsonb

from .db import Store
from .ml.config import HOLIDAYS, WEEKEND_DOW

LOCAL_TIME = ZoneInfo("Africa/Algiers")
MIN_REFERENCE_DAYS = 5
MAX_REFERENCE_DAYS = 8
RECENT_HISTORY_DAYS = 28
TAIL_THRESHOLD = 0.01
logger = logging.getLogger(__name__)


def reference_dates(day, *, weeks=MAX_REFERENCE_DAYS):
    return [
        candidate
        for week in range(1, weeks + 1)
        if (candidate := day - timedelta(weeks=week)).isoformat() not in HOLIDAYS
    ]


def reference_windows(day):
    if day.isoformat() in HOLIDAYS:
        return {}
    weekend = day.weekday() in WEEKEND_DOW
    return {
        "recent_same_weekday": reference_dates(day),
        "extended_same_weekday": reference_dates(day, weeks=16),
        "recent_day_type": [
            candidate
            for offset in range(1, RECENT_HISTORY_DAYS + 1)
            if (candidate := day - timedelta(days=offset)).isoformat() not in HOLIDAYS
            and (candidate.weekday() in WEEKEND_DOW) == weekend
        ],
    }


def assess(count, declined, reference):
    """Return the strongest eligible signal using predictive count and rejection tails."""
    from scipy.stats import betabinom, nbinom, poisson

    if len(reference) < MIN_REFERENCE_DAYS:
        return {"state": "insufficient_history", "signal": None}
    counts = [payments for payments, _ in reference]
    expected = mean(counts)
    spread = variance(counts)
    if spread > expected > 0:
        size = expected**2 / (spread - expected)
        distribution = nbinom(size, size / (size + expected))
    else:
        distribution = poisson(expected)
    expected_rate = None
    scores = {}
    if expected >= 5 and count < expected:
        scores["DROP_VOLUME"] = distribution.cdf(count)
    if count >= 5 and count > expected:
        scores["SURGE_VOLUME"] = distribution.sf(count - 1)
    total, rejected = sum(counts), sum(value for _, value in reference)
    if total >= 30:
        alpha, beta = rejected + 0.5, total - rejected + 0.5
        expected_rate = alpha / (alpha + beta)
        if count >= 10 and declined / count > expected_rate:
            scores["SPIKE_DECLINED"] = betabinom.sf(declined - 1, count, alpha, beta)
    winner = min(scores, key=scores.get) if scores else None
    return {
        "state": "scored",
        "signal": winner if winner and scores[winner] <= TAIL_THRESHOLD else None,
        "expected_count": round(expected, 2),
        "expected_rejection_rate": round(expected_rate, 4) if expected_rate is not None else None,
    }


def score_merchants(rows, day, windows, excluded, recent_live):
    merchants = defaultdict(dict)
    categories = {}
    for row in sorted(rows, key=lambda row: row["day"]):
        merchant = row["merchant_id"]
        merchants[merchant][row["day"]] = (row["n"], row["declined"])
        categories[merchant] = row["category"]
    items = []
    primary_days = set(windows.get("recent_same_weekday", ())) | {day}
    for merchant, days in sorted(merchants.items()):
        primary_observations = days.keys() & primary_days
        if not primary_observations and merchant not in recent_live:
            continue
        first_seen = min(days)
        reference_days = []
        baseline = {}
        for source, dates in windows.items():
            if source == "recent_same_weekday":
                earliest = min(primary_observations, default=day)
            elif merchant in recent_live:
                earliest = first_seen
            else:
                break
            comparable = [
                reference
                for reference in dates
                if earliest <= reference and (merchant, reference) not in excluded
            ][:MAX_REFERENCE_DAYS]
            if len(comparable) >= MIN_REFERENCE_DAYS:
                reference_days = comparable
                baseline = {
                    "baseline_source": source,
                    "reference_start": comparable[-1].isoformat(),
                    "reference_end": comparable[0].isoformat(),
                }
                break
            if len(comparable) > len(reference_days):
                reference_days = comparable
        count, declined = days.get(day, (0, 0))
        result = assess(
            count, declined, [days.get(reference, (0, 0)) for reference in reference_days]
        )
        items.append(
            {
                "merchant_id": merchant,
                "merchant_category": categories[merchant],
                "count": count,
                "declined": declined,
                "reference_days": len(reference_days),
                **baseline,
                **result,
            }
        )
    return items


def ingestion_ready(conn, settings, through):
    row = conn.execute(
        "select exists(select 1 from pipeline.worker_state "
        "where consumer_group=%s and version=%s and state='running' "
        "and heartbeat_at >= now() - interval '30 seconds') "
        "and exists(select 1 from pipeline.cdc_heartbeat "
        "where updated_at >= now() - interval '60 seconds') "
        "and not exists(select 1 from public.training_transactions t "
        "left join pipeline.transaction_results r on r.version=%s and r.source_id=t.id "
        "where t.source_split='live' and t.transaction_date>=%s and t.transaction_date<%s "
        "and (r.source_id is null or r.state='pending')) as ready",
        (
            settings.consumer_group,
            settings.version,
            settings.version,
            through.replace(hour=0, minute=0, tzinfo=None),
            through.replace(tzinfo=None),
        ),
    ).fetchone()
    return row["ready"]


def snapshot_inputs(conn, version, through, *, use_aggregates=True):
    day = through.date()
    windows = reference_windows(day)
    prior = sorted({date for window in windows.values() for date in window})
    # A reference day needs published network activity and a complete processing ledger.
    covered = conn.execute(
        "select candidate.day from unnest(%s::date[]) as candidate(day) where exists("
        "select 1 from pipeline.cleaned_transactions c where c.version=%s "
        "and c.transaction_day=candidate.day and c.published_at is not null "
        "and c.source_split<>'test') and not exists("
        "select 1 from public.training_transactions t left join pipeline.transaction_results r "
        "on r.source_id=t.id and r.version=%s "
        "where t.transaction_day=candidate.day and t.source_split<>'test' "
        "and (r.source_id is null or r.state='pending'))",
        (prior, version, version),
    ).fetchall()
    days = {row["day"] for row in covered}
    windows = {
        source: [date for date in dates if date in days] for source, dates in windows.items()
    }
    days = sorted(days)
    if use_aggregates:
        minute = through.hour * 60 + through.minute
        rows = conn.execute(
            """select merchant_id,day,max(category) as category,
                      coalesce(sum(payments) filter (where minute<%s),0)::int as n,
                      coalesce(sum(declined) filter (where minute<%s),0)::int as declined
               from pipeline.published_payment_minutes where version=%s and payments>0
               and ((day=any(%s) and source_split<>'test')
                    or (day=%s and source_split='live' and minute<%s))
               group by merchant_id,day""",
            (minute, minute, version, days, day, minute),
        ).fetchall()
    else:
        rows = conn.execute(
            "select t.merchant_id,t.transaction_day as day,"
            "max(t.categories->>'merchant_category') as category,"
            "count(*) filter (where local_clock<%s) as n,"
            "count(*) filter (where local_clock<%s "
            "and lower(t.categories->>'transaction_status')='declined') as declined "
            "from pipeline.cleaned_transactions t "
            "cross join lateral (select timezone('Africa/Algiers',t.event_timestamp)::time "
            "as local_clock) clock "
            "where t.version=%s and t.published_at is not null and ("
            "(t.transaction_day=any(%s) and t.source_split<>'test') or "
            "(t.transaction_day=%s and t.source_split='live' and t.event_timestamp<%s)) "
            "group by t.merchant_id,t.transaction_day",
            (through.time(), through.time(), version, days, day, through),
        ).fetchall()
    excluded = conn.execute(
        "select merchant_id,date as day from pipeline.labels where is_anomaly=1 and date=any(%s) "
        "union select d.merchant_id,d.day from pipeline.detection_days d "
        "where d.day=any(%s) and d.payload->>'is_anomaly'='1' "
        "and d.run_id=(select id from pipeline.detection_runs where version=%s "
        "and state='completed' order by completed_at desc,id desc limit 1)",
        (days, days, version),
    ).fetchall()
    recent_live = conn.execute(
        "select merchant_id from unnest(%s::text[]) as candidate(merchant_id) where exists("
        "select 1 from pipeline.cleaned_transactions c where c.version=%s "
        "and c.merchant_id=candidate.merchant_id and c.source_split='live' "
        "and c.transaction_day between %s and %s and c.event_timestamp<%s "
        "and c.published_at is not null)",
        (
            sorted({row["merchant_id"] for row in rows}),
            version,
            day - timedelta(days=RECENT_HISTORY_DAYS),
            day,
            through,
        ),
    ).fetchall()
    return (
        rows,
        windows,
        {(row["merchant_id"], row["day"]) for row in excluded},
        {row["merchant_id"] for row in recent_live},
    )


def publish_snapshot(store, settings, now=None):
    through = (now or datetime.now(UTC)).astimezone(LOCAL_TIME).replace(second=0, microsecond=0)
    with store.connection() as conn:
        conn.execute("set transaction isolation level repeatable read")
        conn.execute("set local statement_timeout = '15s'")
        if not conn.execute(
            "select pg_try_advisory_xact_lock(hashtextextended(%s,0)) as acquired",
            (f"intraday-{settings.version}",),
        ).fetchone()["acquired"]:
            return
        # The replay clock advances only after the coordinator's stronger CDC barrier.
        ready = bool(settings.simulation_id) or ingestion_ready(conn, settings, through)
        items = []
        if ready:
            rows, windows, excluded, recent_live = snapshot_inputs(
                conn, settings.version, through, use_aggregates=settings.use_incremental_aggregates
            )
            items = score_merchants(rows, through.date(), windows, excluded, recent_live)
        conn.execute(
            "insert into pipeline.intraday_snapshots "
            "(version,id,day,evaluated_through,state,items) values (%s,%s,%s,%s,%s,%s) "
            "on conflict (version) do update set id=excluded.id,day=excluded.day,"
            "evaluated_through=case when excluded.state='ingestion_delayed' "
            "and intraday_snapshots.day=excluded.day then intraday_snapshots.evaluated_through "
            "else excluded.evaluated_through end,"
            "items=case when excluded.state='ingestion_delayed' "
            "and intraday_snapshots.day=excluded.day then intraday_snapshots.items "
            "else excluded.items end,state=excluded.state,published_at=clock_timestamp()",
            (
                settings.version,
                uuid4(),
                through.date(),
                through if ready else None,
                "current" if ready else "ingestion_delayed",
                Jsonb(items),
            ),
        )


def run(settings):
    stop = threading.Event()
    for signum in (signal.SIGTERM, signal.SIGINT):
        signal.signal(signum, lambda *_: stop.set())
    store = Store(settings.database_url).open()
    try:
        while not stop.is_set():
            try:
                publish_snapshot(store, settings)
            except Exception as exc:
                logger.warning("Intraday scoring failed (%s)", type(exc).__name__)
            now = datetime.now(UTC)
            stop.wait(60 - now.second - now.microsecond / 1_000_000)
    finally:
        store.close()
