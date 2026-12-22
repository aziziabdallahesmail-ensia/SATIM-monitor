"""Operator-facing monitoring routes. Anomaly routes serve the AI engine's stored results."""

import asyncio
import csv
from datetime import UTC, date, datetime
from functools import lru_cache
from io import StringIO
from threading import Lock
from time import monotonic
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, Path, Query, Response
from fastapi.responses import StreamingResponse
from pydantic import Field

from . import (
    anomaly_results,
    detection_results,
    insights,
    intraday_results,
    live_results,
    operations,
    reports,
    response_schemas,
)
from .analytics import Analytics
from .schemas import (
    ActivityFilters,
    Anomaly,
    AnomalyExplanation,
    AnomalyList,
    AnomalyType,
    Breakdown,
    Context,
    Criticality,
    DetectionStatus,
    Dimension,
    FilterOptions,
    Granularity,
    IntradaySnapshot,
    MerchantDetail,
    MerchantList,
    ModelCard,
    Operator,
    Summary,
    TransactionContext,
    TransactionDetail,
    TransactionDetection,
    TransactionList,
    Trends,
)


def csv_line(values, writer, buffer):
    writer.writerow(values)
    content = buffer.getvalue()
    buffer.seek(0)
    buffer.truncate(0)
    return content


class TrendQuery(ActivityFilters):
    granularity: Granularity = "daily"


class BreakdownQuery(ActivityFilters):
    group_by: Dimension = "payment_channel"
    limit: int = Field(default=100, ge=1, le=200)
    offset: int = Field(default=0, ge=0, le=1000000)


class MerchantQuery(ActivityFilters):
    q: str | None = Field(default=None, min_length=1, max_length=200)
    sort_by: Literal["merchant_id", "transaction_count", "total_amount", "last_transaction_at"] = (
        "merchant_id"
    )
    order: Literal["asc", "desc"] = "asc"
    limit: int = Field(default=50, ge=1, le=200)
    offset: int = Field(default=0, ge=0, le=1000000)


class TransactionQuery(ActivityFilters):
    sort_by: Literal["timestamp", "amount", "merchant_id", "transaction_id"] = "timestamp"
    order: Literal["asc", "desc"] = "desc"
    limit: int = Field(default=50, ge=1, le=200)
    offset: int = Field(default=0, ge=0, le=1000000)


class AnomalyQuery(ActivityFilters):
    anomaly_type: AnomalyType | None = None
    criticality: Criticality | None = None
    limit: int = Field(default=50, ge=1, le=200)
    offset: int = Field(default=0, ge=0, le=1000000)


def filters_from(query):
    return ActivityFilters.model_validate(
        query.model_dump(include=set(ActivityFilters.model_fields))
    )


def monitoring_router(settings, database, authenticate):
    router = APIRouter(dependencies=[Depends(authenticate)])

    def analytics():
        with database.session() as session:
            yield Analytics(session, settings)

    service = Annotated[Analytics, Depends(analytics)]

    @router.get("/auth/me", response_model=Operator)
    def me(operator: Annotated[Operator, Depends(authenticate)]):
        return operator

    @router.get("/dashboard/summary", response_model=Summary)
    def summary(query: Annotated[ActivityFilters, Query()], db: service):
        return db.summary(db.context(query))

    @router.get("/dashboard/trends", response_model=Trends)
    def trends(query: Annotated[TrendQuery, Query()], db: service):
        return db.trends(db.context(filters_from(query)), query.granularity)

    @router.get("/dashboard/breakdown", response_model=Breakdown)
    def breakdown(query: Annotated[BreakdownQuery, Query()], db: service):
        return db.breakdown(
            db.context(filters_from(query)), query.group_by, query.limit, query.offset
        )

    @router.get("/data/status", response_model=Context)
    def data_status(query: Annotated[ActivityFilters, Query()], db: service):
        return db.context(query)

    @router.get("/filters", response_model=FilterOptions)
    def filters(query: Annotated[ActivityFilters, Query()], db: service):
        return db.filter_options(db.context(query))

    @router.get("/merchants", response_model=MerchantList)
    def merchants(query: Annotated[MerchantQuery, Query()], db: service):
        return db.merchants(
            db.context(filters_from(query)),
            query.q,
            query.sort_by,
            query.order,
            query.limit,
            query.offset,
        )

    @router.get("/merchants/{merchant_id}", response_model=MerchantDetail)
    def merchant(
        merchant_id: Annotated[str, Path(min_length=1, max_length=200)],
        query: Annotated[ActivityFilters, Query()],
        db: service,
    ):
        if query.merchant_id and query.merchant_id != merchant_id:
            raise HTTPException(422, "merchant_id filter must match the requested merchant")
        return db.merchant_detail(db.context(query.model_copy(update={"merchant_id": merchant_id})))

    @router.get("/transactions", response_model=TransactionList)
    def transactions(query: Annotated[TransactionQuery, Query()], db: service):
        return db.transactions(
            db.context(filters_from(query)), query.sort_by, query.order, query.limit, query.offset
        )

    @router.get("/transactions/{transaction_id}", response_model=TransactionDetail)
    def transaction(transaction_id: Annotated[int, Path(gt=0)], db: service):
        return db.transaction_detail(transaction_id)

    @router.get("/transactions/{transaction_id}/context", response_model=TransactionContext)
    def transaction_context(transaction_id: Annotated[int, Path(gt=0)], db: service):
        return db.transaction_context(transaction_id)

    status_lock = Lock()
    status_cached = None
    status_expires = 0.0

    def read_status():
        nonlocal status_cached, status_expires
        with status_lock:
            if status_cached is None or monotonic() >= status_expires:
                with database.session() as session:
                    status_cached = response_schemas.LiveStatus.model_validate(
                        detection_results.live_status(session, settings)
                    )
                status_expires = monotonic() + 1
            return status_cached

    @router.get(
        "/live/status",
        response_model=response_schemas.LiveStatus,
        response_model_exclude_unset=True,
    )
    def live_status(response: Response, shared: bool = False):
        response.headers["Cache-Control"] = "no-store"
        if shared:
            return read_status()
        with database.session() as session:
            return detection_results.live_status(session, settings)

    @router.get("/live/events", response_class=StreamingResponse)
    async def live_events():
        if not settings.live_events_enabled:
            raise HTTPException(404, "Live streaming is disabled")

        async def events():
            last = None
            sent = monotonic()
            while True:
                snapshot = await asyncio.to_thread(read_status)
                if snapshot != last:
                    yield f"data: {snapshot.model_dump_json(exclude_unset=True)}\n\n"
                    last = snapshot
                    sent = monotonic()
                elif monotonic() - sent >= 15:
                    yield ": heartbeat\n\n"
                    sent = monotonic()
                await asyncio.sleep(1)

        return StreamingResponse(
            events(),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"},
        )

    @router.get("/live/metrics", response_model=response_schemas.LiveMetrics)
    def live_metrics(db: service):
        return detection_results.live_metrics(db.session, settings.version)

    @router.get("/detection/intraday", response_model=IntradaySnapshot)
    def intraday(query: Annotated[ActivityFilters, Query()], db: service, response: Response):
        response.headers["Cache-Control"] = "no-store"
        return intraday_results.snapshot(db.session, settings, query)

    @router.get("/detection/status", response_model=DetectionStatus)
    def detection_status(db: service):
        return detection_results.status(db.session, settings)

    @router.get("/transactions/{transaction_id}/detection", response_model=TransactionDetection)
    def transaction_detection(transaction_id: Annotated[int, Path(gt=0)], db: service):
        return detection_results.transaction(db.session, settings, transaction_id)

    def unavailable():
        return HTTPException(
            503, {"code": "detection_unavailable", "message": "Detection unavailable"}
        )

    def anomaly_page(session, filters, anomaly_type, level, limit, offset=0):
        if settings.detection_results_source == "database":
            result = detection_results.list_anomalies(
                session, settings.version, filters, anomaly_type, level, limit, offset
            )
            if result is None:
                return AnomalyList(limit=limit, offset=offset)
            total, items = result
            return AnomalyList(
                availability="available",
                message="Merchant-day anomaly episodes",
                total=total,
                items=items,
                limit=limit,
                offset=offset,
            )
        # Results come from the AI engine's artifacts, never from training labels.
        try:
            total, items = anomaly_results.list_anomalies(
                filters, anomaly_type, level, limit, offset
            )
        except anomaly_results.ResultsUnavailable:
            return AnomalyList(limit=limit, offset=offset)
        return AnomalyList(
            availability="available",
            message="Anomaly episodes detected by the AI engine",
            total=total,
            items=items,
            limit=limit,
            offset=offset,
        )

    @router.get("/anomalies", response_model=AnomalyList)
    def anomalies(query: Annotated[AnomalyQuery, Query()], db: service):
        return anomaly_page(
            db.session,
            filters_from(query),
            query.anomaly_type,
            query.criticality,
            query.limit,
            query.offset,
        )

    @router.get("/reports/dashboard.pdf", response_class=Response)
    def dashboard_report(query: Annotated[reports.ReportQuery, Query()], db: service):
        def listing(filters, kind, level, limit):
            return anomaly_page(db.session, filters, kind, level, limit)

        data = reports.collect(
            db,
            listing,
            query.filters(),
            query.sections,
            datetime.now(UTC),
        )
        if settings.detection_results_source == "database":
            run = detection_results.latest(db.session, settings.version)
            data.evaluated_through = run["cutoff"] if run else None
        return Response(
            reports.render_pdf(data),
            media_type="application/pdf",
            headers={
                "Content-Disposition": f'attachment; filename="{reports.filename(data)}"',
                "Cache-Control": "no-store",
            },
        )

    @router.get("/anomalies/{anomaly_id}", response_model=Anomaly)
    def anomaly(anomaly_id: Annotated[str, Path(min_length=1, max_length=200)], db: service):
        if settings.detection_results_source == "database":
            found = detection_results.get_anomaly(db.session, settings.version, anomaly_id)
            if found is None:
                raise HTTPException(404, "Anomaly not found")
            return found
        try:
            found = anomaly_results.get_anomaly(anomaly_id)
        except anomaly_results.ResultsUnavailable:
            raise unavailable() from None
        if found is None:
            raise HTTPException(404, "Anomaly not found")
        return found

    @router.get("/anomalies/{anomaly_id}/explanation", response_model=AnomalyExplanation)
    def explanation(anomaly_id: Annotated[str, Path(min_length=1, max_length=200)], db: service):
        if settings.detection_results_source == "database":
            found = detection_results.get_anomaly(
                db.session, settings.version, anomaly_id, explanation=True
            )
            if found is None:
                raise HTTPException(404, "Anomaly not found")
            return found
        try:
            found = anomaly_results.explanation(anomaly_id)
        except anomaly_results.ResultsUnavailable:
            raise unavailable() from None
        if found is None:
            raise HTTPException(404, "Anomaly not found")
        return found

    @router.get("/model", response_model=ModelCard)
    def model(db: service):
        if settings.detection_results_source == "database":
            return detection_results.model_card(db.session, settings.version)
        try:
            return anomaly_results.model_card()
        except anomaly_results.ResultsUnavailable:
            raise unavailable() from None

    # ---- operator insights from the AI engine's stored results (read-only, no database)
    def insight_unavailable(message: str):
        return HTTPException(503, {"code": "insight_unavailable", "message": message})

    def served(db, fn, *args, episode_id=None):
        try:
            if settings.detection_results_source == "database":
                with live_results.use(db, episode_id):
                    return fn(*args)
            return fn(*args)
        except anomaly_results.ResultsUnavailable:
            raise unavailable() from None
        except insights.InsightUnavailable as exc:
            raise insight_unavailable(str(exc)) from None

    @router.get(
        "/insights/status",
        response_model=response_schemas.InsightsStatus,
        response_model_exclude_unset=True,
    )
    def insights_status(db: service):
        return served(db, lambda: insights.meta() | {"forecast": insights.forecast_status()})

    @router.get(
        "/anomalies/{anomaly_id}/xai",
        response_model=response_schemas.AnomalyXai,
        response_model_exclude_unset=True,
    )
    def anomaly_xai(
        db: service,
        anomaly_id: Annotated[str, Path(min_length=1, max_length=200)],
        merchant_id: Annotated[str | None, Query(min_length=1, max_length=200)] = None,
        start: Annotated[date | None, Query()] = None,
        end: Annotated[date | None, Query()] = None,
    ):
        found = served(
            db, insights.anomaly_xai, anomaly_id, merchant_id, start, end, episode_id=anomaly_id
        )
        if found is None:
            raise HTTPException(404, "Anomaly not found")
        return found

    @router.get(
        "/anomalies/{anomaly_id}/root-cause",
        response_model=response_schemas.AnomalyRootCause,
        response_model_exclude_unset=True,
    )
    def anomaly_root_cause(
        db: service,
        anomaly_id: Annotated[str, Path(min_length=1, max_length=200)],
        merchant_id: Annotated[str | None, Query(min_length=1, max_length=200)] = None,
        start: Annotated[date | None, Query()] = None,
        end: Annotated[date | None, Query()] = None,
    ):
        found = served(
            db, insights.root_cause, anomaly_id, merchant_id, start, end, episode_id=anomaly_id
        )
        if found is None:
            raise HTTPException(404, "Anomaly not found")
        return found

    @router.get(
        "/triage", response_model=response_schemas.TriageQueue, response_model_exclude_unset=True
    )
    def triage(db: service, as_of: Annotated[date | None, Query()] = None):
        return served(db, insights.triage, as_of)

    @router.get(
        "/network/incidents",
        response_model=response_schemas.NetworkIncidents,
        response_model_exclude_unset=True,
    )
    def network_incidents(db: service):
        return served(db, insights.network)

    @router.get(
        "/merchants/{merchant_id}/brief",
        response_model=response_schemas.MerchantBrief,
        response_model_exclude_unset=True,
    )
    def merchant_brief(
        db: service, merchant_id: Annotated[str, Path(min_length=1, max_length=200)]
    ):
        found = served(db, insights.brief, merchant_id)
        if found is None:
            raise HTTPException(404, "Merchant not found")
        return found

    @router.get(
        "/forecast", response_model=response_schemas.ForecastData, response_model_exclude_unset=True
    )
    def forecast(
        db: service,
        target: Annotated[Literal["n_tx", "amt_acc"], Query()] = "n_tx",
        merchant_id: Annotated[str | None, Query(min_length=1, max_length=200)] = None,
    ):
        return served(db, insights.forecast, target, merchant_id)

    @router.get(
        "/model/lab",
        response_model=response_schemas.ModelLabResponse,
        response_model_exclude_unset=True,
    )
    def model_lab(db: service):
        return served(db, insights.model_lab)

    # ---- operator screens computed from the engine's stored results (operations.py)
    @router.get(
        "/ops/overview",
        response_model=response_schemas.OverviewData,
        response_model_exclude_unset=True,
    )
    def ops_overview(
        db: service,
        start_date: Annotated[date | None, Query()] = None,
        end_date: Annotated[date | None, Query()] = None,
        merchant_category: Annotated[str | None, Query(max_length=200)] = None,
        merchant_id: Annotated[str | None, Query(min_length=1, max_length=200)] = None,
        source_split: Annotated[Literal["train", "test", "live"] | None, Query()] = None,
        payment_channel: Annotated[str | None, Query(min_length=1, max_length=200)] = None,
        transaction_status: Annotated[str | None, Query(min_length=1, max_length=200)] = None,
    ):
        return served(
            db,
            lambda: operations.overview(
                start_date,
                end_date,
                merchant_category,
                merchant_id,
                source_split,
                channel=payment_channel,
                status=transaction_status,
            ),
        )

    @router.get(
        "/ops/context",
        response_model=response_schemas.OpsContext,
        response_model_exclude_unset=True,
    )
    def ops_context(query: Annotated[ActivityFilters, Query()], db: service):
        def resolve():
            start, end = operations.period(
                query.start_date, query.end_date, query.source_split, unsplit="all"
            )
            return operations.context(
                start,
                end,
                query.merchant_category,
                query.merchant_id,
                query.source_split,
                query.payment_channel,
                query.transaction_status,
            )

        return served(db, resolve)

    summary_lock = Lock()

    @lru_cache(maxsize=32)
    def dashboard_summary(filters_json, _second):
        query = ActivityFilters.model_validate_json(filters_json)
        with database.session() as session:
            db = Analytics(session, settings)
            result = served(
                db,
                lambda: operations.overview(
                    query.start_date,
                    query.end_date,
                    query.merchant_category,
                    query.merchant_id,
                    query.source_split,
                    channel=query.payment_channel,
                    status=query.transaction_status,
                    compact=True,
                ),
            )
        return response_schemas.OverviewSummary.model_validate(result)

    @router.get(
        "/ops/overview/summary",
        response_model=response_schemas.OverviewSummary,
        response_model_exclude_unset=True,
    )
    def ops_summary(query: Annotated[ActivityFilters, Query()]):
        # Same-scope refreshes share one consistent database snapshot for up to a second.
        with summary_lock:
            return dashboard_summary(query.model_dump_json(), int(monotonic()))

    @router.get(
        "/ops/root-cause",
        response_model=response_schemas.RootCauseData,
        response_model_exclude_unset=True,
    )
    def ops_root_cause(
        db: service,
        start_date: Annotated[date | None, Query()] = None,
        end_date: Annotated[date | None, Query()] = None,
        day: Annotated[date | None, Query()] = None,
    ):
        return served(db, operations.root_cause, start_date, end_date, day)

    @router.get(
        "/ops/merchants",
        response_model=response_schemas.MerchantDirectory,
        response_model_exclude_unset=True,
    )
    def ops_merchants(
        db: service,
        start_date: Annotated[date | None, Query()] = None,
        end_date: Annotated[date | None, Query()] = None,
        merchant_category: Annotated[str | None, Query(max_length=200)] = None,
        q: Annotated[str | None, Query(max_length=200)] = None,
        status: Annotated[response_schemas.HealthStatus | None, Query()] = None,
        limit: Annotated[int | None, Query(ge=1, le=200)] = None,
        offset: Annotated[int, Query(ge=0, le=1_000_000)] = 0,
    ):
        return served(
            db,
            lambda: operations.merchants(
                start_date,
                end_date,
                merchant_category,
                q=q,
                status=status,
                limit=limit,
                offset=offset,
            ),
        )

    @router.get("/ops/merchants.csv", response_class=StreamingResponse)
    def ops_merchants_csv(
        db: service,
        start_date: Annotated[date | None, Query()] = None,
        end_date: Annotated[date | None, Query()] = None,
        merchant_category: Annotated[str | None, Query(max_length=200)] = None,
        q: Annotated[str | None, Query(max_length=200)] = None,
        status: Annotated[response_schemas.HealthStatus | None, Query()] = None,
    ):
        result = served(
            db,
            lambda: operations.merchants(
                start_date,
                end_date,
                merchant_category,
                q=q,
                status=status,
            ),
        )
        columns = (
            "merchant_id",
            "category",
            "health",
            "status",
            "transactions",
            "accepted_value_dzd",
            "anomaly_days",
            "episodes",
            "last_flagged",
        )

        def csv_lines():
            buffer = StringIO()
            writer = csv.writer(buffer)
            yield csv_line(columns, writer, buffer)
            for merchant in result["items"]:
                values = [merchant.get(k) for k in columns]
                values[5] = merchant["accepted_value"]
                # Spreadsheet applications evaluate leading formula characters in text cells.
                for index in (0, 1):
                    value = values[index]
                    if isinstance(value, str) and value.lstrip().startswith(("=", "+", "-", "@")):
                        values[index] = "'" + value
                yield csv_line(values, writer, buffer)

        return StreamingResponse(
            csv_lines(),
            media_type="text/csv",
            headers={"Content-Disposition": 'attachment; filename="merchants-health.csv"'},
        )

    @router.get(
        "/ops/merchants/{merchant_id}",
        response_model=response_schemas.MerchantOps,
        response_model_exclude_unset=True,
    )
    def ops_merchant(
        db: service,
        merchant_id: Annotated[str, Path(min_length=1, max_length=200)],
        start_date: Annotated[date | None, Query()] = None,
        end_date: Annotated[date | None, Query()] = None,
        anomaly_id: Annotated[str | None, Query(min_length=1, max_length=200)] = None,
    ):
        found = served(
            db, operations.merchant, merchant_id, start_date, end_date, episode_id=anomaly_id
        )
        if found is None:
            raise HTTPException(404, "Merchant not found")
        return found

    @router.get(
        "/ops/merchants/{merchant_id}/hours/{day}",
        response_model=response_schemas.DayHours,
        response_model_exclude_unset=True,
    )
    def ops_anomaly_hours(
        db: service,
        merchant_id: Annotated[str, Path(min_length=1, max_length=200)],
        day: Annotated[date, Path()],
        anomaly_id: Annotated[str | None, Query(min_length=1, max_length=200)] = None,
    ):
        found = served(
            db, operations.anomaly_day_hours, merchant_id, day.isoformat(), episode_id=anomaly_id
        )
        if found is None:
            raise insight_unavailable("Hourly activity has not been exported yet")
        return found

    @router.get(
        "/ops/value-case",
        response_model=response_schemas.ValueCaseInputs,
        response_model_exclude_unset=True,
    )
    def ops_value_case(db: service):
        return served(db, operations.value_case)

    return router
