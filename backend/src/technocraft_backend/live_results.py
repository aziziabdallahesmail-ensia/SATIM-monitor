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
            "select i.* from pipeline.detection_insights i join pipeline.detection_runs r "
            "on r.id=i.run_id where r.version=:version and r.state='completed' and i.kind=:kind "
            "order by r.completed_at desc,r.id desc limit 1",
            kind=f"forecast_{target}",
        ).first()

    @cached_property
    def activity_scores(self):
        """Use canonical payments for actuals, and the completed run for model fields."""
        rows = self.rows(
            "select merchant_id,transaction_day::text as date_str,source_split as split, "
            "min(categories->>'merchant_category') as merchant_category,count(*) as n_tx, "
            "count(*) filter(where lower(categories->>'transaction_status')='accepted') as n_acc, "
            "count(*) filter(where lower(categories->>'transaction_status')='declined') as n_dec, "
            "coalesce(sum(amount) filter("
            "where lower(categories->>'transaction_status')='accepted'),0) as amt_acc "
            "from pipeline.cleaned_transactions where version=:version and source_split<>'test' "
            "group by merchant_id,transaction_day,source_split"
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
        frame = self.scores.drop(columns=counts).merge(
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
            "select merchant_id,transaction_day::text as day, "
            "extract(hour from timezone('Africa/Algiers',event_timestamp))::int as hour, "
            "categories->>'payment_channel' as channel, "
            "count(*) as n, "
            "count(*) filter("
            "where lower(categories->>'transaction_status')='accepted') as accepted, "
            "count(*) filter("
            "where lower(categories->>'transaction_status')='declined') as declined "
            "from pipeline.cleaned_transactions where version=:version and source_split<>'test' "
            "group by merchant_id,transaction_day,3,4"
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

    def dates(self, start=None, end=None, split=None):
        dates = self.scores if self.pinned else self.activity_scores
        if split:
            dates = dates[dates.split == split]
        if not end:
            if not dates.empty:
                end = pd.Timestamp(dates.date_str.max()).date()
            else:
                context = self.db.context(ActivityFilters(source_split=split))
                end = context.coverage.end_date or datetime.now(LOCAL_TIME).date()
            if not split and not self.db.settings.simulation_id:
                end = max(end, datetime.now(LOCAL_TIME).date())
            if start:
                end = max(start, end)
        if not start:
            start = end - timedelta(days=29)
            if not dates.empty:
                start = min(end, max(start, pd.Timestamp(dates.date_str.min()).date()))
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
