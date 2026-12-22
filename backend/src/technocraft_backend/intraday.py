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
from .ml.config import HOLIDAYS

LOCAL_TIME = ZoneInfo("Africa/Algiers")
MIN_REFERENCE_DAYS = 5
TAIL_THRESHOLD = 0.01
logger = logging.getLogger(__name__)


def reference_dates(day):
    return [
        candidate
        for week in range(1, 9)
        if (candidate := day - timedelta(weeks=week)).isoformat() not in HOLIDAYS
    ]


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


def score_merchants(rows, day, reference_days, excluded):
    merchants = defaultdict(dict)
    categories = {}
    for row in sorted(rows, key=lambda row: row["day"]):
        merchant = row["merchant_id"]
        merchants[merchant][row["day"]] = (row["n"], row["declined"])
        categories[merchant] = row["category"]
    items = []
    for merchant, days in sorted(merchants.items()):
        first_seen = min(days)
        comparable = [
            days.get(reference, (0, 0))
            for reference in reference_days
            if first_seen <= reference and (merchant, reference) not in excluded
        ]
        count, declined = days.get(day, (0, 0))
        result = assess(count, declined, comparable)
        items.append(
            {
                "merchant_id": merchant,
                "merchant_category": categories[merchant],
                "count": count,
                "declined": declined,
                "reference_days": len(comparable),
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
    prior = reference_dates(day) if day.isoformat() not in HOLIDAYS else []
    # A reference day needs published network activity and a complete processing ledger.
    covered = conn.execute(
        "select distinct c.transaction_day as day from pipeline.cleaned_transactions c "
        "where c.version=%s and c.published_at is not null and c.source_split<>'test' "
        "and c.transaction_day=any(%s) and not exists("
        "select 1 from public.training_transactions t left join pipeline.transaction_results r "
        "on r.source_id=t.id and r.version=c.version "
        "where t.transaction_day=c.transaction_day and t.source_split<>'test' "
        "and (r.source_id is null or r.state='pending'))",
        (version, prior),
    ).fetchall()
    days = [row["day"] for row in covered]
    if use_aggregates:
        minute = through.hour * 60 + through.minute
        rows = conn.execute(
            """select merchant_id,day,max(category) as category,
                      coalesce(sum(payments) filter (where minute<%s),0)::int as n,
                      coalesce(sum(declined) filter (where minute<%s),0)::int as declined
               from pipeline.published_payment_minutes where version=%s and payments>0
               and (day=any(%s) or (day=%s and source_split='live' and minute<%s))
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
    return rows, days, {(row["merchant_id"], row["day"]) for row in excluded}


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
            rows, days, excluded = snapshot_inputs(
                conn, settings.version, through, use_aggregates=settings.use_incremental_aggregates
            )
            items = score_merchants(rows, through.date(), days, excluded)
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
