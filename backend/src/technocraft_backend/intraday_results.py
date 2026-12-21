"""Read the latest provisional snapshot through the authenticated monitoring API."""

from datetime import UTC, datetime, timedelta

from sqlalchemy import text
from sqlmodel import select

from .analytics import Analytics
from .intraday import LOCAL_TIME
from .models import CleanTransaction


def snapshot(session, settings, filters=None, *, metadata_only=False, replay=None):
    if settings.detection_results_source != "database":
        return {"state": "disabled"}
    now = datetime.now(UTC)
    if settings.simulation_id:
        if replay is None:
            replay = (
                session.execute(
                    text("select current_day,completed_through from simulation.run where id=:id"),
                    {"id": settings.simulation_id},
                )
                .mappings()
                .first()
            )
        day = replay["current_day"] if replay else None
        if day is None:
            return {"state": "waiting"}
        if replay["completed_through"] and replay["completed_through"] >= day:
            return {"state": "outside_period", "day": day}
    else:
        day = now.astimezone(LOCAL_TIME).date()

    if filters and (
        filters.source_split not in (None, "live")
        or (filters.start_date and filters.start_date > day)
        or (filters.end_date and filters.end_date < day)
    ):
        return {"state": "outside_period", "day": day}

    columns = "id,evaluated_through,state,published_at" + ("" if metadata_only else ",items")
    row = (
        session.execute(
            text(
                f"select {columns} from pipeline.intraday_snapshots "
                "where version=:version and day=:day"
            ),
            {"version": settings.version, "day": day},
        )
        .mappings()
        .first()
    )
    if row is None:
        return {"state": "waiting", "day": day}
    status = row["state"]
    if not settings.simulation_id and now - row["published_at"] > timedelta(seconds=150):
        status = "stale"
    result = {
        "id": str(row["id"]),
        "state": status,
        "day": day,
        "evaluated_through": row["evaluated_through"],
    }
    if metadata_only:
        return result

    items = row["items"]
    if filters:
        items = _filter_items(session, settings, filters, row["evaluated_through"], day, items)
    return {**result, "items": items}


def _filter_items(session, settings, filters, through, day, items):
    if filters.payment_channel or filters.transaction_status:
        if through is None:
            return []
        analytics = Analytics(session, settings)
        scope = filters.model_copy(
            update={"start_date": day, "end_date": day, "source_split": "live"}
        )
        merchants = set(
            session.exec(
                select(CleanTransaction.merchant_id)
                .where(
                    *analytics.conditions(scope),
                    CleanTransaction.published_at.is_not(None),
                    CleanTransaction.event_timestamp < through,
                )
                .distinct()
            )
        )
        items = [item for item in items if item["merchant_id"] in merchants]
    return [
        item
        for item in items
        if (not filters.merchant_id or item["merchant_id"] == filters.merchant_id)
        and (
            not filters.merchant_category or item["merchant_category"] == filters.merchant_category
        )
    ]
