"""Read a consistent operational snapshot inside the monitoring API's read-only session."""

from contextlib import contextmanager
from contextvars import ContextVar
from datetime import datetime, timedelta
from functools import cached_property

import numpy as np
import pandas as pd
from fastapi import HTTPException
from pydantic import ValidationError
from sqlalchemy import select, text

from . import detection_results
from .analytics import LOCAL_TIME
from .models import CleanTransaction
from .schemas import ActivityFilters

current = ContextVar("live_results", default=None)

SCORE_DEFAULTS = {
    "merchant_id": None,
    "merchant_category": None,
    "date_str": None,
    "split": None,
    "n_tx": 0,
    "n_acc": 0,
    "n_dec": 0,
    "amt_acc": 0.0,
    "is_anomaly": 0,
    "anomaly_score": np.nan,
    "exp_n_tx": np.nan,
    "health": np.nan,
    "holiday_factor": 1.0,
    "episode_id": None,
    "criticality": None,
    "incident_id": None,
    "signal": None,
}


def score_frame(payloads):
    frame = pd.DataFrame(payloads)
    for column, default in SCORE_DEFAULTS.items():
        if column not in frame:
            frame[column] = pd.Series(default, index=frame.index, dtype="object")
    frame["date"] = pd.to_datetime(frame.date_str)
    for column in ("anomaly_score", "exp_n_tx", "health", "holiday_factor", "amt_acc"):
        frame[column] = pd.to_numeric(frame[column], errors="coerce")
    return frame


class LiveResults:
    def __init__(self, analytics, run, *, pinned=False):
        self.db = analytics
        self.pinned = pinned
        self.run = run
        self.run_id = run["id"] if run else None
        self.cutoff = run["cutoff"].isoformat() if run and run["cutoff"] else None
        self._insights = {}

    def rows(self, statement, **params):
        return self.db.session.execute(
            text(statement), {"version": self.db.version, "run": self.run_id, **params}
        ).mappings()

    @cached_property
    def scores(self):
        rows = self.rows(
            "select payload from pipeline.detection_days where run_id=:run order by day,merchant_id"
        )
        frame = score_frame([r["payload"] for r in rows])
        frame["split"] = frame.split.replace({"test": "live"})
        return frame

    def flagged_through(self, end):
        rows = self.rows(
            "select payload from pipeline.detection_days where run_id=:run "
            "and day<=cast(:day as date) and payload->>'is_anomaly'='1' "
            "order by day,merchant_id",
            day=end,
        )
        return score_frame([r["payload"] for r in rows])

    def run_bounds(self):
        return self.rows(
            "select min(day) as first,max(day) as last "
            "from pipeline.detection_days where run_id=:run"
        ).one()

    @cached_property
    def episodes(self):
        rows = self.rows("select payload,facts from pipeline.detection_episodes where run_id=:run")
        return {r["payload"]["id"]: r for r in rows}

    @cached_property
    def facts(self):
        saved = self.insight("facts")
        if saved is not None:
            return {tuple(key.split("|", 1)): value for key, value in saved.items()}
        return {
            (
                row["payload"]["merchant_id"],
                row["facts"].get("date", row["payload"]["period"]["end_date"]),
            ): row["facts"]
            for row in self.episodes.values()
        }

    def insight(self, kind):
        if kind not in self._insights:
            row = self.rows(
                "select payload from pipeline.detection_insights where run_id=:run and kind=:kind",
                kind=kind,
            ).first()
            self._insights[kind] = row["payload"] if row else None
        return self._insights[kind]

    def forecast_record(self, target):
        return self.rows(
            "select i.*,r.cutoff from pipeline.detection_insights i join pipeline.detection_runs r "
            "on r.id=i.run_id where r.version=:version and r.state='completed' and i.kind=:kind "
            "order by r.completed_at desc,r.id desc limit 1",
            kind=f"forecast_{target}",
        ).first()

    @property
    def metrics_source(self):
        if self.db.settings.use_incremental_aggregates:
            return "pipeline.merchant_hourly_metrics"
        return """(
            select version,transaction_day as day,merchant_id,source_split,
                   coalesce(categories->>'merchant_category','Unknown') as category,
                   coalesce(categories->>'payment_channel','Unknown') as channel,
                   coalesce(categories->>'transaction_status','Unknown') as status,
                   extract(hour from timezone('Africa/Algiers',event_timestamp))::int as hour,
                   1 as payments,amount
            from pipeline.cleaned_transactions
        ) as payment_metrics"""

    @property
    def daily_source(self):
        if self.db.settings.use_incremental_aggregates:
            return "pipeline.merchant_daily_metrics"
        return self.metrics_source

    @cached_property
    def activity_scores(self):
        return self.scoped_scores()

    def scoped_scores(self, start=None, end=None, merchant=None, split=None):
        """Join grouped canonical actuals with only the requested merchant-days."""
        start = start or "0001-01-01"
        end = end or "9999-12-31"
        params = {"start": start, "end": end, "merchant": merchant, "split": split}
        scope = (
            " and day between cast(:start as date) and cast(:end as date)"
            " and (cast(:merchant as text) is null or merchant_id=:merchant)"
        )
        score_rows = self.rows(
            "select payload from pipeline.detection_days where run_id=:run" + scope,
            **params,
        )
        scores = score_frame([r["payload"] for r in score_rows])
        scores["split"] = scores.split.replace({"test": "live"})
        if split:
            scores = scores[scores.split == split]
        if self.pinned:
            return scores
        rows = self.rows(
            "select merchant_id,day::text as date_str,source_split as split, "
            "min(category) as merchant_category,sum(payments)::bigint as n_tx, "
            "coalesce(sum(payments) filter(where lower(status)='accepted'),0)::bigint as n_acc, "
            "coalesce(sum(payments) filter(where lower(status)='declined'),0)::bigint as n_dec, "
            "coalesce(sum(amount) filter(where lower(status)='accepted'),0) as amt_acc "
            f"from {self.daily_source} where version=:version and source_split<>'test'"
            + scope
            + " and (cast(:split as text) is null or source_split=:split)"
            " group by merchant_id,day,source_split",
            **params,
        )
        actuals = pd.DataFrame(
            list(rows),
            columns=[
                "merchant_id",
                "date_str",
                "split",
                "merchant_category",
                "n_tx",
                "n_acc",
                "n_dec",
                "amt_acc",
            ],
        )
        keys = ["merchant_id", "date_str", "split"]
        counts = ["n_tx", "n_acc", "n_dec", "amt_acc"]
        frame = scores.drop(columns=counts).merge(
            actuals, on=keys, how="outer", suffixes=("", "_actual")
        )
        frame["merchant_category"] = frame.merchant_category_actual.combine_first(
            frame.merchant_category
        ).fillna("Unknown")
        for column in counts + ["is_anomaly"]:
            frame[column] = pd.to_numeric(frame[column], errors="coerce").fillna(0)
        frame["date"] = pd.to_datetime(frame.date_str)
        return frame.sort_values(keys).reset_index(drop=True)

    @cached_property
    def activity(self):
        return self.scoped_activity()

    def scoped_activity(self, start="0001-01-01", end="9999-12-31", merchant=None):
        if self.pinned:
            data = self.insight("activity")
            if data is None:
                from .insights import InsightUnavailable

                raise InsightUnavailable("Hourly activity is unavailable for this detection run.")
            channel = data["channel_hour"]
            merchant = data["merchant_hour"]
            return (
                data["channels"],
                pd.DataFrame(channel["rows"], columns=channel["columns"]),
                pd.DataFrame(merchant["rows"], columns=merchant["columns"]),
            )
        records = self.rows(
            "select merchant_id,day::text,hour,channel,sum(payments)::bigint as n,"
            "coalesce(sum(payments) filter(where lower(status)='accepted'),0)::bigint as accepted,"
            "coalesce(sum(payments) filter(where lower(status)='declined'),0)::bigint as declined "
            f"from {self.metrics_source} where version=:version and source_split<>'test' "
            "and day between cast(:start as date) and cast(:end as date) "
            "and (cast(:merchant as text) is null or merchant_id=:merchant) "
            "group by merchant_id,day,hour,channel",
            start=start,
            end=end,
            merchant=merchant,
        )
        data = pd.DataFrame(
            list(records),
            columns=["merchant_id", "day", "hour", "channel", "n", "accepted", "declined"],
        )
        names = sorted(set(data.channel.fillna("Unknown")))
        data["channel"] = data.channel.fillna("Unknown").map(
            {name: i for i, name in enumerate(names)}
        )
        data["other"] = data.n - data.accepted - data.declined
        parts = data.groupby(["day", "channel", "hour"], as_index=False)[["n", "declined"]].sum()
        merchants = data.groupby(["merchant_id", "day", "hour"], as_index=False)[
            ["accepted", "declined", "other"]
        ].sum()
        return names, parts, merchants

    def merchants_with(self, start, end, channel, status):
        filters = ActivityFilters(
            start_date=start, end_date=end, payment_channel=channel, transaction_status=status
        )
        return set(
            self.db.session.exec(
                select(CleanTransaction.merchant_id).where(*self.db.conditions(filters)).distinct()
            )
        )

    def bounds(self, split=None):
        return self.rows(
            "select min(first) as first, max(last) as last from ("
            "select min(day) as first,max(day) as last from pipeline.detection_days "
            "where run_id=:run and (cast(:split as text) is null or "
            "(case when payload->>'split'='test' then 'live' else payload->>'split' end)=:split) "
            f"union all select min(day),max(day) from {self.daily_source} "
            "where version=:version and not :pinned and source_split<>'test' "
            "and (cast(:split as text) is null or source_split=:split)) periods",
            pinned=self.pinned,
            split=split,
        ).one()

    def dates(self, start=None, end=None, split=None):
        bounds = self.bounds(split)
        if not end:
            end = bounds["last"]
            if end is None:
                context = self.db.context(ActivityFilters(source_split=split))
                end = context.coverage.end_date or datetime.now(LOCAL_TIME).date()
            if not split and not self.db.settings.simulation_id:
                end = max(end, datetime.now(LOCAL_TIME).date())
            if start:
                end = max(start, end)
        if not start:
            start = end - timedelta(days=29)
            if bounds["first"]:
                start = min(end, max(start, bounds["first"]))
        try:
            filters = ActivityFilters(start_date=start, end_date=end, source_split=split)
        except ValidationError:
            raise HTTPException(422, "Choose a valid date range of at most 366 days") from None
        return filters.start_date.isoformat(), filters.end_date.isoformat()


@contextmanager
def use(analytics, episode_id=None):
    run = detection_results.latest(analytics.session, analytics.version)
    if episode_id:
        run = detection_results.first(
            analytics.session,
            "select r.* from pipeline.detection_runs r join pipeline.detection_episodes e "
            "on e.run_id=r.id where e.id=:episode and r.version=:version and r.state='completed'",
            episode=episode_id,
            version=analytics.version,
        )
    token = current.set(LiveResults(analytics, run, pinned=episode_id is not None))
    try:
        yield current.get()
    finally:
        current.reset(token)
