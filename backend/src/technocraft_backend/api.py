"""Authenticated monitoring, operational status, and feature retrieval API."""

from contextlib import asynccontextmanager
from functools import lru_cache

from fastapi import Depends, FastAPI, HTTPException
from fastapi.exception_handlers import request_validation_exception_handler
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from sqlalchemy.exc import SQLAlchemyError

from . import response_schemas
from .alerts_routes import alerts_router
from .analytics import AnalyticsDatabase
from .assistant import AssistantService
from .assistant_routes import assistant_router
from .auth import authentication
from .config import Settings
from .db import Store
from .feature_store import Features
from .profiling_routes import profiling_router
from .routes import monitoring_router


def create_app(
    settings: Settings | None = None,
    *,
    store=None,
    features=None,
    analytics_db=None,
    assistant_service=None,
) -> FastAPI:
    settings = settings or Settings.from_env()
    own_store = store is None
    dsn = settings.api_database_url or (
        store.pool.conninfo if store is not None else settings.database_url
    )
    database = store or Store(dsn)
    own_analytics = analytics_db is None
    analytics_database = analytics_db or AnalyticsDatabase(dsn)
    feature_client = features
    assistant = assistant_service or AssistantService(settings)

    @asynccontextmanager
    async def lifespan(app):
        if own_store:
            database.open()
        try:
            await assistant.open()
            yield
        finally:
            await assistant.close()
            if own_analytics:
                analytics_database.close()
            if own_store:
                database.close()

    @lru_cache(maxsize=1)
    def get_features():
        return feature_client or Features(dsn, database.artifact(settings.version))

    app = FastAPI(
        title="SATIM Monitoring Backend",
        version="0.1.0",
        lifespan=lifespan,
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
    )
    authenticate = authentication(settings)
    if settings.simulation_id:
        from .simulation import simulation_router

        app.include_router(simulation_router(settings, database, authenticate))

        @app.middleware("http")
        async def simulation_boundary(request, call_next):
            # Replay uses the standard read API on an isolated database.
            path = request.url.path
            if path.startswith(("/assistant", "/alerts")) or (
                request.method not in ("GET", "HEAD", "OPTIONS") and path != "/simulation/control"
            ):
                return JSONResponse(status_code=404, content={"detail": "Unavailable in replay"})
            response = await call_next(request)
            response.headers["Cache-Control"] = "no-store"
            return response

    app.include_router(monitoring_router(settings, analytics_database, authenticate))
    app.include_router(profiling_router(settings, analytics_database, authenticate))
    app.include_router(assistant_router(assistant, authenticate))
    app.include_router(alerts_router(settings, database, authenticate))
    if settings.cors_origins:
        app.add_middleware(
            CORSMiddleware,
            allow_origins=list(settings.cors_origins),
            allow_methods=["GET", "POST", "PATCH", "DELETE"],
            allow_headers=["Authorization", "Content-Type"],
            expose_headers=["Content-Disposition"],
        )

    @app.exception_handler(SQLAlchemyError)
    async def database_error(request, exc):
        return JSONResponse(status_code=503, content={"detail": "Monitoring data unavailable"})

    @app.exception_handler(RequestValidationError)
    async def invalid_request(request, exc):
        if request.url.path.startswith("/assistant/"):
            return JSONResponse(
                status_code=422,
                content={"detail": "Invalid assistant request or context size"},
                headers={"Cache-Control": "no-store"},
            )
        return await request_validation_exception_handler(request, exc)

    @app.exception_handler(Exception)
    async def unexpected_error(request, exc):
        return JSONResponse(status_code=500, content={"detail": "Internal server error"})

    @app.get(
        "/healthz",
        response_model=response_schemas.HealthResponse,
        response_model_exclude_unset=True,
    )
    def health():
        return {"status": "ok"}

    @app.get(
        "/pipeline/status",
        response_model=response_schemas.PipelineStatus,
        response_model_exclude_unset=True,
        dependencies=[Depends(authenticate)],
    )
    def status():
        try:
            result = database.status(settings.version)
            from .monitoring import kafka_lag, replication_slot

            result["consumer_lag"] = kafka_lag(settings)
            result["replication_slot"] = replication_slot(database, settings.slot_name)
            import httpx

            try:
                response = httpx.get(
                    f"{settings.connect_url}/connectors/{settings.connector_name}/status", timeout=2
                )
                response.raise_for_status()
                payload = response.json()
                result["connector"] = {
                    "state": payload.get("connector", {}).get("state"),
                    "tasks": [
                        {"id": task["id"], "state": task["state"]}
                        for task in payload.get("tasks", [])
                    ],
                }
            except Exception:
                result["connector"] = {"state": "unavailable"}
            accounted = sum(result["records"].values())
            result["unprocessed_source_transactions"] = max(
                0, result["source_transactions"] - accounted
            )
            result["backfill_state"] = (
                "caught_up"
                if accounted == result["source_transactions"]
                and result["ingested_labels"] == result["source_labels"]
                and not result["pending_publications"]
                else "catching_up"
            )
            return result
        except Exception:
            raise HTTPException(status_code=503, detail="Pipeline status unavailable") from None

    @app.get(
        "/features/schema",
        response_model=response_schemas.FeatureSchema,
        response_model_exclude_unset=True,
        dependencies=[Depends(authenticate)],
    )
    def schema():
        try:
            return database.artifact(settings.version).schema()
        except Exception:
            raise HTTPException(status_code=503, detail="Feature schema unavailable") from None

    @app.get(
        "/transactions/{transaction_id}/features",
        response_model=response_schemas.TransactionFeatures,
        response_model_exclude_unset=True,
        dependencies=[Depends(authenticate)],
    )
    def transaction(transaction_id: int):
        try:
            result = database.transaction_result(settings.version, transaction_id)
            if result is None:
                raise HTTPException(status_code=404, detail="Transaction not processed")
            result["version"] = settings.version
            result["features"] = None
            if result["published_at"]:
                result["features"] = get_features().online(result["canonical_id"])
            return result
        except HTTPException:
            raise
        except Exception:
            raise HTTPException(status_code=503, detail="Feature retrieval unavailable") from None

    return app
