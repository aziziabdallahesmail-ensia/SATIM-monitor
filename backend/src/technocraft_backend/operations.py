"""Operator views computed from the AI engine's stored results (read-only, no database).

Every number shown on the Overview, Root cause, Merchants and Value case screens is computed
here from ``artifacts/merchant_day_scores.csv`` (the engine's scored merchant-days), the
systemic incidents and ``artifacts/insights/activity.json`` (hourly payment counts, see
``ml/pipeline/export_activity.py``). The web console only draws them.

Periods default to the evaluation (test) period, except on the overview, where "All data splits"
means the whole dataset and a chosen split shows its own period.
"""

from __future__ import annotations

import json
import math
from datetime import date
from functools import lru_cache

import numpy as np
import pandas as pd

from . import anomaly_results, insights, live_results
from .ml import config as ml_config
from .schemas import ActivityFilters

SIGNALS = ml_config.SIGNALS  # code -> (label, family, owner team)


class ActivityUnavailable(insights.InsightUnavailable):
    pass


# ------------------------------------------------------------------ shared helpers
def _signal_label(code) -> str | None:
    return SIGNALS.get(code, (None,))[0] if isinstance(code, str) else None


def _owner(code) -> str | None:
    return SIGNALS.get(code, (None, None, None))[2] if isinstance(code, str) else None


def _alpha() -> float:
    lab = insights._insight("model_lab.json") or {}
    return float(lab.get("dispersion_alpha") or 0.1)


def _holidays() -> dict[str, str]:
    lab = insights._insight("model_lab.json") or {}
    return dict(lab.get("holidays") or ml_config.HOLIDAYS)


def _f(value, digits: int = 2):
    if value is None:
        return None
    try:
        v = float(value)
    except (TypeError, ValueError):
        return None
    return None if math.isnan(v) or math.isinf(v) else round(v, digits)


def _scores():
    live = live_results.current.get()
    return live.activity_scores if live and not live.pinned else insights.scores()


def bounds() -> dict:
    s = _scores()
    test = s[s.split == "test"]
    train = s[s.split == "train"]
    return {
        "first": s.date_str.min(),
        "last": s.date_str.max(),
        "test_start": test.date_str.min() if len(test) else s.date_str.min(),
        "test_end": test.date_str.max() if len(test) else s.date_str.max(),
        "train_start": train.date_str.min() if len(train) else s.date_str.min(),
        "train_end": train.date_str.max() if len(train) else s.date_str.max(),
    }


def period(
    start: date | None, end: date | None, split: str | None = None, *, unsplit: str = "test"
) -> tuple[str, str]:
    """Chosen dates, else the chosen split's own period.

    ``train`` is the historical period, ``test`` the evaluation period. Without a split the
    default is ``unsplit``: the evaluation period, or ``"all"`` for the whole dataset (the
    overview's "All data splits").
    """
    if live := live_results.current.get():
        return live.dates(start, end, split)
    b = bounds()
    if not start and not end:
        chosen = split or unsplit
        if chosen == "train":
            return b["train_start"], b["train_end"]
        if chosen == "all":
            return b["first"], b["last"]
        return b["test_start"], b["test_end"]
    s = start.isoformat() if start else b["first"]
    e = end.isoformat() if end else b["last"]
    s, e = max(s, b["first"]), min(e, b["last"])
    return (s, e) if s <= e else (e, e)


def previous(start: str, end: str) -> tuple[str, str]:
    s, e = pd.Timestamp(start), pd.Timestamp(end)
    n = int((e - s).days) + 1
    return (s - pd.Timedelta(days=n)).strftime("%Y-%m-%d"), (s - pd.Timedelta(days=1)).strftime(
        "%Y-%m-%d"
    )


def context(
    start: str,
    end: str,
    category: str | None = None,
    merchant: str | None = None,
    split: str | None = None,
    channel: str | None = None,
    status: str | None = None,
) -> dict:
    """Same shape as the database ``Context`` so the console's filter bar works unchanged."""
    if live := live_results.current.get():
        result = live.db.context(
            ActivityFilters(
                start_date=start,
                end_date=end,
                merchant_category=category,
                merchant_id=merchant,
                source_split=split,
                payment_channel=channel,
                transaction_status=status,
            )
        ).model_dump(mode="json")
        result["evaluated_through"] = live.cutoff
        return result
    b = bounds()
    return {
        "version": "engine",
        "timezone": "Africa/Algiers",
        "filters": {
            "start_date": start,
            "end_date": end,
            "merchant_category": category,
            "merchant_id": merchant,
            "source_split": split,
            "payment_channel": channel,
            "transaction_status": status,
        },
        "coverage": {"start_date": b["first"], "end_date": b["last"]},
        "test_period": {"start_date": b["test_start"], "end_date": b["test_end"]},
        "train_period": {"start_date": b["train_start"], "end_date": b["train_end"]},
        "freshness": {
            "latest_transaction_at": None,
            "last_processed_at": None,
            "last_published_at": None,
            "worker_heartbeat_at": None,
            "state": "current",
            "data_available": True,
        },
    }


def _slice(
    start: str,
    end: str,
    category: str | None = None,
    merchant: str | None = None,
    split: str | None = None,
    merchants: set[str] | None = None,
):
    live = live_results.current.get()
    s = live.scoped_scores(start, end, merchant, split) if live else _scores()
    s = s[(s.date_str >= start) & (s.date_str <= end)]
    if category:
        s = s[s.merchant_category == category]
    if merchant:
        s = s[s.merchant_id == merchant]
    if split:
        s = s[s.split == split]
    if merchants is not None:
        s = s[s.merchant_id.isin(merchants)]
    if live_results.current.get() and s.duplicated(["merchant_id", "date_str"]).any():
        keys = ["merchant_id", "date_str"]
        counts = ["n_tx", "n_acc", "n_dec", "amt_acc"]
        totals = s.groupby(keys, as_index=False)[counts].sum()
        s = s.sort_values("is_anomaly", ascending=False).drop_duplicates(keys).drop(columns=counts)
        s = s.merge(totals, on=keys)
    return s


# Official transaction files (both splits), read for merchant-level channel/status scoping.
# Only these columns are loaded: card identifiers never enter this module.
TRANSACTION_FILES = ("X_train_transactions.csv", "X_test_transactions.csv")
MISSING = "__MISSING__"  # the console's value for an unrecorded channel or status


@lru_cache(maxsize=2)
def _read_transactions(_stamp: tuple) -> pd.DataFrame:
    frames = [
        pd.read_csv(
            ml_config.DATA_DIR / name,
            usecols=["merchant_id", "transaction_date", "payment_channel", "transaction_status"],
            dtype=str,
            keep_default_na=False,
        )
        for name in TRANSACTION_FILES
        if (ml_config.DATA_DIR / name).is_file()
    ]
    tx = pd.concat(frames, ignore_index=True) if frames else pd.DataFrame()
    if tx.empty:
        return pd.DataFrame(columns=["merchant_id", "day", "channel", "status"])
    return pd.DataFrame(
        {
            "merchant_id": tx.merchant_id,
            "day": tx.transaction_date.str[:10],
            "channel": tx.payment_channel.str.strip().replace("", MISSING),
            "status": tx.transaction_status.str.strip().replace("", MISSING),
        }
    )


def merchants_with(
    start: str, end: str, channel: str | None = None, status: str | None = None
) -> set[str]:
    """Merchants with at least one transaction of this channel/status in the period."""
    if live := live_results.current.get():
        return live.merchants_with(start, end, channel, status)
    stamp = tuple(
        int((ml_config.DATA_DIR / n).stat().st_mtime) if (ml_config.DATA_DIR / n).is_file() else 0
        for n in TRANSACTION_FILES
    )
    tx = _read_transactions(stamp)
    tx = tx[(tx.day >= start) & (tx.day <= end)]
    if channel:
        tx = tx[tx.channel == channel]
    if status:
        tx = tx[tx.status == status]
    return set(tx.merchant_id.unique())


def _kpis(rows: pd.DataFrame) -> dict:
    n_tx = float(rows.n_tx.sum())
    flagged = rows[rows.is_anomaly == 1]
    return {
        "transactions": int(n_tx),
        "accepted_value": _f(rows.amt_acc.fillna(0).sum()),
        "rejection_rate": _f(rows.n_dec.sum() / n_tx, 4) if n_tx else None,
        "anomalous_days": int(len(flagged)),
        "merchants_affected": int(flagged.merchant_id.nunique()),
        "episodes": int(flagged.episode_id.nunique()),
    }


def _comparison(cur: dict, prev_rows: pd.DataFrame, p_start: str, p_end: str) -> dict:
    """KPIs against the previous period of equal length, when the data covers it.

    A period that starts at the beginning of the data (the historical period, the whole
    dataset) has no earlier days: the comparison is then marked unavailable rather than
    shown as a -100 % drop against an empty period.
    """
    prev_start, prev_end = previous(p_start, p_end)
    live = live_results.current.get()
    first_day = live.bounds()["first"] if live else None
    first = (first_day.isoformat() if first_day else None) if live else bounds()["first"]
    available = not pd.isna(first) and prev_start >= first
    prev = _kpis(prev_rows) if available else None
    return {
        "current": cur,
        "previous": prev,
        "change": _change(cur, prev) if prev else dict.fromkeys(cur),
        "comparison": {
            "available": available,
            "start_date": prev_start,
            "end_date": prev_end,
            "data_start": None if pd.isna(first) else first,
        },
    }


def _change(cur: dict, prev: dict) -> dict:
    out = {}
    for k, v in cur.items():
        p = prev.get(k)
        out[k] = _f((v - p) / abs(p), 4) if v is not None and p not in (None, 0) else None
    return out


def _band(rows: pd.DataFrame, alpha: float) -> tuple[float, float, float]:
    """Expected count with a ±2σ band (negative-binomial variance mu + alpha·mu²)."""
    if live_results.current.get() and rows.exp_n_tx.notna().sum() == 0:
        return None, None, None
    mu = rows.exp_n_tx.fillna(0).to_numpy(float)
    sd = math.sqrt(float((mu + alpha * mu**2).sum()))
    exp = float(mu.sum())
    return exp, max(exp - 2 * sd, 0.0), exp + 2 * sd


# ------------------------------------------------------------------ hourly activity
@lru_cache(maxsize=2)
def _read_activity(path: str, _mtime: int):
    data = json.loads(open(path).read())
    ch = pd.DataFrame(data["channel_hour"]["rows"], columns=data["channel_hour"]["columns"])
    mh = pd.DataFrame(data["merchant_hour"]["rows"], columns=data["merchant_hour"]["columns"])
    return data["channels"], ch, mh


def activity(*args):
    if live := live_results.current.get():
        return live.scoped_activity(*args)
    path = insights._artifacts() / "insights" / "activity.json"
    if not path.is_file():
        raise ActivityUnavailable(
            "Hourly maps are produced by `python -m "
            "technocraft_backend.ml.pipeline.export_activity`, then rebuild the backend."
        )
    return _read_activity(str(path), insights._mtime(path))


def _channel_rates(start: str, end: str) -> list[dict]:
    try:
        channels, ch, _ = activity(start, end)
    except ActivityUnavailable:
        return []
    g = ch[(ch.day >= start) & (ch.day <= end)].groupby("channel")[["n", "declined"]].sum()
    out = []
    for i, name in enumerate(channels):
        n = int(g.n.get(i, 0))
        d = int(g.declined.get(i, 0))
        out.append(
            {"channel": name, "payments": n, "rejected": d, "rate": _f(d / n, 4) if n else None}
        )
    return sorted(out, key=lambda r: -(r["rate"] or 0))


# ------------------------------------------------------------------ overview
def _situation(rows: pd.DataFrame, end: str, systemic: list[dict], start: str) -> dict:
    flagged = rows[rows.is_anomaly == 1]
    ongoing = flagged[flagged.date_str == end]
    incidents = [i for i in systemic if start <= i.get("date", "") <= end]
    biggest = max(incidents, key=lambda i: i.get("merchants_impacted", 0), default=None)
    if len(flagged) == 0:
        return {
            "level": "calm",
            "headline": "No anomaly in this period: every merchant behaved as usual.",
            "details": [],
        }
    details = []
    if biggest:
        details.append(
            f"Network incident on {pd.Timestamp(biggest['date']):%a %d %b}: "
            f"{biggest['merchants_impacted']} merchants hit on {biggest['channel']} between "
            f"{biggest['hour_start']:02d}:00 and {biggest['hour_end']:02d}:59 "
            f"({biggest['rate_in_window']:.0%} of payments rejected "
            f"vs {biggest['baseline_rate']:.0%} usually)."
        )
    if len(ongoing):
        details.append(
            f"{ongoing.merchant_id.nunique()} merchant(s) still in anomaly on the last day "
            f"({pd.Timestamp(end):%d %b}): {', '.join(sorted(ongoing.merchant_id.unique())[:5])}."
        )
    crit = flagged[flagged.criticality.astype(str).str.lower() == "critical"].episode_id.nunique()
    level = "incident" if biggest or crit else "watch"
    headline = (
        f"{flagged.episode_id.nunique()} anomaly episodes on "
        f"{flagged.merchant_id.nunique()} merchants"
        f" ({len(flagged)} merchant-days), {crit} of them critical."
    )
    return {"level": level, "headline": headline, "details": details}


def intraday_activity(live, filters, start, end, merchant_scope):
    if start != end or filters.source_split not in (None, "live"):
        return None
    from .intraday import LOCAL_TIME, reference_dates
    from .intraday_results import snapshot

    status = snapshot(live.db.session, live.db.settings, filters, metadata_only=True)
    if not status.get("day") or status["day"].isoformat() != end:
        return None
    cutoff = status.get("evaluated_through")
    if cutoff is None:
        return None
    hour = cutoff.astimezone(LOCAL_TIME).hour
    reference = reference_dates(status["day"])
    rows = live.rows(
        f"""select day,hour,sum(payments)::int as payments
            from {live.metrics_source} where version=:version
            and day=any(:reference) and source_split<>'test'
            and (cast(:merchant as text) is null or merchant_id=:merchant)
            and (cast(:category as text) is null or category=:category)
            and (not :scoped or merchant_id=any(:merchants))
            group by day,hour""",
        reference=reference,
        merchant=filters.merchant_id,
        category=filters.merchant_category,
        scoped=merchant_scope is not None,
        merchants=sorted(merchant_scope or ()),
    ).all()
    historical = {r["day"] for r in rows}
    expected = {}
    for row in rows:
        h = row["hour"]
        expected[h] = expected.get(h, 0) + row["payments"]

    actuals = {
        row["hour"]: row["payments"]
        for row in live.rows(
            """select extract(hour from timezone('Africa/Algiers',event_timestamp))::int as hour,
                      count(*) as payments
               from pipeline.cleaned_transactions
               where version=:version and source_split='live' and transaction_day=:day
               and event_timestamp<:cutoff and published_at is not null
               and (cast(:merchant as text) is null or merchant_id=:merchant)
               and (cast(:category as text) is null or categories->>'merchant_category'=:category)
               and (not :scoped or merchant_id=any(:merchants))
               group by 1""",
            day=status["day"],
            cutoff=cutoff,
            merchant=filters.merchant_id,
            category=filters.merchant_category,
            scoped=merchant_scope is not None,
            merchants=sorted(merchant_scope or ()),
        )
    }
    return {
        "evaluated_through": cutoff,
        "reference_days": len(historical),
        "hours": [
            {
                "hour": h,
                "actual": actuals.get(h, 0),
                "expected": _f(expected.get(h, 0) / len(historical), 1)
                if len(historical) >= 5 and h < hour
                else None,
            }
            for h in range(hour + 1)
        ],
    }


def overview(
    start: date | None,
    end: date | None,
    category: str | None = None,
    merchant: str | None = None,
    split: str | None = None,
    *,
    channel: str | None = None,
    status: str | None = None,
    merchant_scope: set[str] | None = None,
    compact: bool = False,
) -> dict:
    """Network overview from the engine's merchant-day scores.

    A merchant-day score covers all of a merchant's payments, so payment channel and
    transaction status cannot split it. With those filters the overview covers the merchants
    with matching transactions in the period (from the official transaction files, the same
    data the engine scored), and ``transaction_scope`` says so.
    """
    p_start, p_end = period(start, end, split, unsplit="all")
    if merchant_scope is None and (channel or status):
        merchant_scope = merchants_with(p_start, p_end, channel, status)
    rows = _slice(p_start, p_end, category, merchant, split, merchant_scope)
    # The previous period is the same number of days just before, whatever split they belong
    # to: the evaluation period is compared with the last historical days.
    prev_rows = _slice(*previous(p_start, p_end), category, merchant, None, merchant_scope)
    alpha = _alpha()
    holidays = _holidays()
    days = sorted(rows.date_str.unique())

    live = live_results.current.get()
    daily = []
    covered = None
    grouped = rows.groupby("date_str")
    if live and compact:
        covered = {
            r["day"]
            for r in live.rows(
                f"select distinct day::text as day from {live.daily_source} "
                "where version=:version and source_split<>'test' "
                "and day between cast(:start as date) and cast(:end as date) "
                "and (cast(:split as text) is null or source_split=:split)",
                start=p_start,
                end=p_end,
                split=split,
            )
        }
        groups = dict(iter(grouped))
        empty = rows.iloc[:0]
        daily_groups = (
            (day, groups.get(day, empty))
            for day in pd.date_range(p_start, p_end).strftime("%Y-%m-%d")
        )
    else:
        daily_groups = iter(grouped)
    for d, g in daily_groups:
        exp, low, high = _band(g, alpha)
        daily.append(
            {
                "date": d,
                "actual": int(g.n_tx.sum()) if covered is None or d in covered else None,
                "expected": _f(exp, 1),
                "low": _f(low, 1),
                "high": _f(high, 1),
                "flagged_merchants": int(g[g.is_anomaly == 1].merchant_id.nunique()),
                "holiday": holidays.get(d),
            }
        )

    merchants = sorted(rows.merchant_id.unique())
    by_key = rows.set_index(["merchant_id", "date_str"])
    cells = []
    for m in () if compact else merchants:
        line = []
        for d in days:
            if (m, d) in by_key.index:
                r = by_key.loc[(m, d)]
                line.append(
                    {
                        "score": _f(r.anomaly_score, 1),
                        "flagged": int(r.is_anomaly),
                        "signal": _signal_label(r.signal) if r.is_anomaly else None,
                        "actual": int(r.n_tx),
                        "expected": _f(r.exp_n_tx, 1),
                        "episode": r.episode_id if isinstance(r.episode_id, str) else None,
                    }
                )
            else:
                line.append(None)
        cells.append(
            {
                "merchant_id": m,
                "category": rows[rows.merchant_id == m].merchant_category.iloc[0],
                "days": line,
            }
        )

    flagged = rows[rows.is_anomaly == 1]
    by_type = (
        flagged.assign(label=flagged.signal.map(_signal_label))
        .groupby(["signal", "label"])
        .agg(days=("date_str", "size"), episodes=("episode_id", "nunique"))
        .reset_index()
        .sort_values("days", ascending=False)
    )
    systemic = insights._json(anomaly_results.INCIDENTS_FILE) or []
    live = live_results.current.get()
    if live:
        incident_ids = set(flagged.incident_id.dropna())
        systemic = [item for item in systemic if item["incident_id"] in incident_ids]
    try:
        triage = insights.triage(date.fromisoformat(p_end))
    except insights.InsightUnavailable:
        triage = {"incidents": []}
    situation = _situation(rows, p_end, systemic, p_start)
    if live and (not live.cutoff or p_end > live.cutoff):
        situation["details"].append(
            "The intraday panel shows provisional results for the current day."
        )
        if not len(flagged):
            situation["headline"] = (
                "Confirmed results pending for this period"
                if not live.cutoff or p_start > live.cutoff
                else "No confirmed anomalies through the evaluated cutoff"
            )
    visible_episodes = set(flagged.episode_id.dropna())
    top = [
        {
            k: inc.get(k)
            for k in (
                "rank",
                "incident_id",
                "title",
                "scope",
                "status",
                "owner",
                "priority_score",
                "impact_dzd",
                "start",
                "end",
                "n_merchants",
                "anomaly_ids",
                "official_type",
            )
        }
        for inc in triage["incidents"]
        if inc.get("end", "") >= p_start
        and (not live or any(ep in visible_episodes for ep in inc.get("anomaly_ids", ())))
    ][:5]
    cur = _kpis(rows)
    thresholds = (insights._insight("model_lab.json") or {}).get("thresholds", {})
    result = {
        "context": context(p_start, p_end, category, merchant, split, channel, status),
        "transaction_scope": (
            {
                "payment_channel": channel,
                "transaction_status": status,
                "merchants": len(merchant_scope),
            }
            if merchant_scope is not None
            else None
        ),
        "kpis": _comparison(cur, prev_rows, p_start, p_end),
        "situation": situation,
        "daily": daily,
        "by_type": [
            {
                "signal": r.signal,
                "label": r.label,
                "owner": _owner(r.signal),
                "days": int(r.days),
                "episodes": int(r.episodes),
            }
            for r in by_type.itertuples()
        ],
        "priorities": top,
    }
    if compact:
        result["hourly"] = (
            intraday_activity(
                live,
                ActivityFilters.model_validate(result["context"]["filters"]),
                p_start,
                p_end,
                merchant_scope,
            )
            if live
            else None
        )
        result["merchant_health"] = (
            rows.sort_values("date_str")
            .groupby("merchant_id")
            .health.last()
            .map(_status)
            .value_counts()
            .to_dict()
        )
    else:
        result.update(
            {
                "map": {
                    "days": days,
                    "holidays": {d: holidays[d] for d in days if d in holidays},
                    "rows": cells,
                    "threshold_open": thresholds.get("open", ml_config.THRESHOLD_OPEN),
                    "threshold_extend": thresholds.get("extend", ml_config.THRESHOLD_EXTEND),
                },
                "channels": _channel_rates(p_start, p_end),
            }
        )
    return result


# ------------------------------------------------------------------ root cause maps
def root_cause(start: date | None, end: date | None, day: date | None = None) -> dict:
    p_start, p_end = period(start, end)
    rows = _slice(p_start, p_end)
    days = sorted(rows.date_str.unique())
    holidays = _holidays()
    channels, ch, _ = activity(
        min(p_start, day.isoformat()) if day else p_start,
        max(p_end, day.isoformat()) if day else p_end,
    )
    ch = ch[(ch.day >= p_start) & (ch.day <= p_end)]

    per_day = ch.groupby(["channel", "day"])[["n", "declined"]].sum()
    channel_day = []
    for i, name in enumerate(channels):
        line = []
        for d in days:
            if (i, d) in per_day.index:
                n, dec = per_day.loc[(i, d)]
                line.append(
                    {
                        "rate": _f(dec / n, 4) if n else None,
                        "payments": int(n),
                        "rejected": int(dec),
                    }
                )
            else:
                line.append(None)
        channel_day.append({"channel": name, "days": line})

    # activity vs the category's usual level for that weekday (holiday effect NOT removed, so
    # calendar effects stay visible): ratio = actual / (expected / holiday factor)
    usual = rows.exp_n_tx / rows.holiday_factor.replace(0, np.nan).fillna(1)
    cat = (
        rows.assign(usual=usual).groupby(["merchant_category", "date_str"])[["n_tx", "usual"]].sum()
    )
    category_day = []
    for c in sorted(rows.merchant_category.unique()):
        line = []
        for d in days:
            if (c, d) in cat.index:
                a, u = cat.loc[(c, d)]
                line.append(
                    {"ratio": _f(a / u, 3) if u > 0 else None, "actual": int(a), "usual": _f(u, 1)}
                )
            else:
                line.append(None)
        category_day.append({"category": c, "days": line})

    net = ch.groupby("day")[["n", "declined"]].sum()
    net = net[net.n >= 20]
    worst = (net.declined / net.n).idxmax() if len(net) else p_end
    focus = day.isoformat() if day else worst
    hours = ch[ch.day == focus].groupby(["channel", "hour"])[["n", "declined"]].sum()
    channel_hour = []
    for i, name in enumerate(channels):
        line = []
        for h in range(24):
            if (i, h) in hours.index:
                n, dec = hours.loc[(i, h)]
                line.append(
                    {
                        "rate": _f(dec / n, 4) if n else None,
                        "payments": int(n),
                        "rejected": int(dec),
                    }
                )
            else:
                line.append(None)
        channel_hour.append({"channel": name, "hours": line})

    flagged = rows[rows.is_anomaly == 1]
    per = flagged.groupby("date_str").merchant_id.nunique()
    return {
        "context": context(p_start, p_end),
        "days": days,
        "holidays": {d: holidays[d] for d in days if d in holidays},
        "channel_day": channel_day,
        "category_day": category_day,
        "focus_day": focus,
        "worst_day": worst,
        "channel_hour": channel_hour,
        "flagged_per_day": [
            {"date": d, "merchants": int(per.get(d, 0)), "holiday": holidays.get(d)} for d in days
        ],
    }


# ------------------------------------------------------------------ merchants
def _merchant_health(rows, merchant, end):
    if live := live_results.current.get():
        match = live.rows(
            "select payload->>'health' as health from pipeline.detection_days "
            "where run_id=:run and merchant_id=:merchant and day <= cast(:end as date) "
            "and payload->>'health' is not null order by day desc limit 1",
            merchant=merchant,
            end=end,
        ).first()
        return _f(match["health"], 1) if match else None
    health = rows.health.dropna()
    return _f(health.iloc[-1], 1) if len(health) else None


def _status(health) -> str:
    if health is None or pd.isna(health):
        return "Unknown"
    return "Healthy" if health >= 80 else "Under watch" if health >= 50 else "Needs action"


def merchants(
    start: date | None,
    end: date | None,
    category: str | None = None,
    *,
    q=None,
    status=None,
    limit=None,
    offset=0,
) -> dict:
    p_start, p_end = period(start, end)
    rows = _slice(p_start, p_end, category)
    days = sorted(rows.date_str.unique())
    out = []
    live = live_results.current.get()
    health_by_merchant = {}
    if live:
        health_by_merchant = {
            row["merchant_id"]: _f(row["health"], 1)
            for row in live.rows(
                "select distinct on (merchant_id) merchant_id,payload->>'health' as health "
                "from pipeline.detection_days where run_id=:run and day<=cast(:end as date) "
                "and merchant_id=any(:merchants) and payload->>'health' is not null "
                "order by merchant_id,day desc",
                end=p_end,
                merchants=rows.merchant_id.unique().tolist(),
            )
        }
    for m, g in rows.groupby("merchant_id"):
        g = g.sort_values("date_str")
        category_name = g.merchant_category.iloc[0]
        if q and q.casefold() not in f"{m} {category_name}".casefold():
            continue
        health = health_by_merchant.get(m) if live else _merchant_health(g, m, p_end)
        flagged = g[g.is_anomaly == 1]
        worst = flagged.loc[flagged.anomaly_score.idxmax()] if len(flagged) else None
        spark = dict(zip(g.date_str, g.n_tx.astype(int), strict=True))
        out.append(
            {
                "merchant_id": m,
                "category": category_name,
                "health": health,
                "min_health": _f(g.health.min(), 1),
                "status": _status(health),
                "transactions": int(g.n_tx.sum()),
                "accepted_value": _f(g.amt_acc.fillna(0).sum()),
                "anomaly_days": int(len(flagged)),
                "episodes": int(flagged.episode_id.nunique()),
                "last_flagged": flagged.date_str.max() if len(flagged) else None,
                "worst_type": _signal_label(worst.signal) if worst is not None else None,
                "worst_criticality": str(worst.criticality).lower() if worst is not None else None,
                "spark": [spark.get(d) for d in days],
                "spark_flagged": [int(d in set(flagged.date_str)) for d in days],
            }
        )
    out.sort(key=lambda r: (r["health"] if r["health"] is not None else 101, r["merchant_id"]))
    counts = {
        k: sum(1 for r in out if r["status"] == k)
        for k in ("Healthy", "Under watch", "Needs action", "Unknown")
    }
    if status:
        out = [r for r in out if r["status"] == status]
    result = {"context": context(p_start, p_end, category), "days": days, "counts": counts}
    if limit is not None:
        result["total"] = len(out)
        out = out[offset : offset + limit]
    result["items"] = out
    return result


def merchant(merchant_id: str, start: date | None, end: date | None) -> dict | None:
    live = live_results.current.get()
    if (
        live
        and not live.rows(
            f"select exists(select from {live.daily_source} where not :pinned "
            "and version=:version and merchant_id=:merchant and source_split<>'test') or "
            "exists(select from pipeline.detection_days "
            "where run_id=:run and merchant_id=:merchant) "
            "as present",
            pinned=live.pinned,
            merchant=merchant_id,
        ).one()["present"]
    ):
        return None
    if not live and merchant_id not in set(_scores().merchant_id):
        return None
    p_start, p_end = period(start, end)
    rows = _slice(p_start, p_end, merchant=merchant_id).sort_values("date_str")
    prev_rows = _slice(*previous(p_start, p_end), merchant=merchant_id)
    alpha = _alpha()
    holidays = _holidays()
    all_facts = insights.facts()
    daily = []
    for r in rows.itertuples():
        mu = _f(r.exp_n_tx, 4)
        if mu is None and not live_results.current.get():
            mu = 0.0
        sd = math.sqrt(mu + alpha * mu * mu) if mu is not None else None
        daily.append(
            {
                "date": r.date_str,
                "actual": int(r.n_tx),
                "expected": _f(mu, 1),
                "low": _f(max(mu - 2 * sd, 0), 1) if sd is not None else None,
                "high": _f(mu + 2 * sd, 1) if sd is not None else None,
                "flagged": int(r.is_anomaly),
                "score": _f(r.anomaly_score, 1),
                "signal": _signal_label(r.signal) if r.is_anomaly else None,
                "health": _f(r.health, 1),
                "episode": r.episode_id if isinstance(r.episode_id, str) and r.is_anomaly else None,
                "holiday": holidays.get(r.date_str),
            }
        )
    episodes = []
    flagged = rows[rows.is_anomaly == 1]
    for ep, g in flagged.groupby("episode_id"):
        worst = g.loc[g.anomaly_score.idxmax()]
        f = all_facts.get((merchant_id, worst.date_str), {})
        episodes.append(
            {
                "anomaly_id": ep,
                "start": g.date_str.min(),
                "end": g.date_str.max(),
                "days": int(len(g)),
                "type": _signal_label(worst.signal),
                "owner": _owner(worst.signal),
                "criticality": str(worst.criticality).lower(),
                "peak_score": _f(g.anomaly_score.max(), 1),
                "impact_dzd": _f(
                    sum(
                        float(all_facts.get((merchant_id, d), {}).get("impact_dzd") or 0)
                        for d in g.date_str
                    ),
                    0,
                ),
                "headline": (f.get("text_en") or {}).get("headline"),
                "network_incident": worst.incident_id
                if isinstance(worst.incident_id, str)
                else None,
            }
        )
    episodes.sort(key=lambda e: e["start"], reverse=True)
    hour_day = None
    try:
        _, _, mh = activity(p_start, p_end, merchant_id)
        mine = mh[(mh.merchant_id == merchant_id) & (mh.day >= p_start) & (mh.day <= p_end)]
        tot = mine.assign(n=mine.accepted + mine.declined + mine.other).set_index(["day", "hour"]).n
        days = sorted(rows.date_str.unique())
        hour_day = {
            "days": days,
            "hours": [[int(tot.get((d, h), 0)) for d in days] for h in range(24)],
        }
    except ActivityUnavailable:
        pass
    cur = _kpis(rows)
    health = _merchant_health(rows, merchant_id, p_end)
    return {
        "context": context(p_start, p_end),
        "merchant_id": merchant_id,
        "category": rows.merchant_category.iloc[0] if len(rows) else None,
        "health": health,
        "status": _status(health),
        "kpis": _comparison(cur, prev_rows, p_start, p_end),
        "daily": daily,
        "episodes": episodes,
        "hour_day": hour_day,
    }


def anomaly_day_hours(merchant_id: str, day: str) -> dict | None:
    """Payments per hour of one merchant-day by outcome, with the merchant's typical day."""
    live = live_results.current.get()
    s = (
        live.scoped_scores(end=day, merchant=merchant_id)
        if live and live.pinned
        else insights.scores()
    )
    normal_days = s[
        (s.merchant_id == merchant_id) & (s.is_anomaly == 0) & (s.date_str < day)
    ].date_str
    normal_days = sorted(normal_days)[-28:]
    try:
        _, _, mh = activity(min([day, *normal_days]), day, merchant_id)
    except ActivityUnavailable:
        return None
    mine = mh[mh.merchant_id == merchant_id]
    today = mine[mine.day == day].set_index("hour")
    ref = mine[mine.day.isin(normal_days)]
    typical = ref.assign(n=ref.accepted + ref.declined + ref.other).groupby("hour").n.sum() / max(
        len(normal_days), 1
    )
    return {
        "merchant_id": merchant_id,
        "date": day,
        "reference_days": len(normal_days),
        "hours": [
            {
                "hour": h,
                "accepted": int(today.accepted.get(h, 0)),
                "rejected": int(today.declined.get(h, 0)),
                "other": int(today.other.get(h, 0)),
                "typical": _f(typical.get(h, 0.0), 2),
            }
            for h in range(24)
        ],
    }


# ------------------------------------------------------------------ value case
def value_case() -> dict:
    """Measured inputs of the value calculator (detection quality + observed incident volume)."""
    ev = insights._json("evaluation.json") or {}
    sel = (insights._json(anomaly_results.SELECTION_FILE) or {}).get("anomaly", {})
    engine = ev.get("train_metrics") or {}
    naive = ((ev.get("alternatives") or {}).get("A1_naive_3sigma") or {}).get("train") or {}
    held = sel.get("official_test_oof") or {}
    b = bounds()
    if live := live_results.current.get():
        if live.scores.empty:
            raise insights.InsightUnavailable("Waiting for the first completed detection run.")
        observed = live.scores[live.scores.split == "live"]
        if observed.empty:
            raise insights.InsightUnavailable("Waiting for the first evaluated live period.")
        first, last = observed.date_str.min(), observed.date_str.max()
        b["test_start"], b["test_end"] = first, last
        rows = _slice(first, last, split="live")
    else:
        rows = _slice(b["test_start"], b["test_end"])
    flagged = rows[rows.is_anomaly == 1]
    all_facts = insights.facts()
    impacts = [
        sum(
            float(all_facts.get((g.merchant_id.iloc[0], d), {}).get("impact_dzd") or 0)
            for d in g.date_str
        )
        for _, g in flagged.groupby("episode_id")
    ]
    n_days = (pd.Timestamp(b["test_end"]) - pd.Timestamp(b["test_start"])).days + 1
    episodes = flagged.episode_id.nunique()
    return {
        "period": {"start_date": b["test_start"], "end_date": b["test_end"], "days": n_days},
        "merchants": int(insights.scores().merchant_id.nunique()),
        "episodes_observed": int(episodes),
        "episodes_per_year": _f(episodes / n_days * 365, 0),
        "median_impact_dzd": _f(float(np.median(impacts)) if impacts else 0, 0),
        "mean_impact_dzd": _f(float(np.mean(impacts)) if impacts else 0, 0),
        "mean_episode_days": _f(flagged.groupby("episode_id").size().mean() if episodes else 0, 1),
        "accepted_value_per_day": _f(rows.amt_acc.fillna(0).sum() / n_days, 0),
        "detection": {
            "engine": {
                "recall": _f(engine.get("recall"), 4),
                "precision": _f(engine.get("precision"), 4),
                "held_out_f1": _f(held.get("f1"), 4),
                "mean_detection_delay_days": _f(engine.get("mean_detection_delay_days"), 2),
            },
            "three_sigma": {
                "recall": _f(naive.get("recall"), 4),
                "precision": _f(naive.get("precision"), 4),
                "mean_detection_delay_days": _f(naive.get("mean_detection_delay_days"), 2),
            },
            "measured_on": "labelled training days (same protocol for both methods)",
        },
    }
