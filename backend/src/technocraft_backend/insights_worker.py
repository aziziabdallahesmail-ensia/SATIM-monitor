"""Publish optional model insights independently of ingestion and confirmed detection."""

import logging
import signal
import threading

import psycopg
from psycopg.types.json import Jsonb

from .db import Store
from .detection_inputs import json_safe
from .live_results import score_frame
from .ml.extensions.forecast import run_forecast
from .ml.pipeline.export_insights import build_forecast
from .ml.pipeline.export_rootcause import build_rootcause

logger = logging.getLogger(__name__)
KINDS = ("forecast_n_tx", "forecast_amt_acc", "rootcause")


def cycle(store, version, lease, stop):
    with store.connection() as conn:
        latest = conn.execute(
            "select id,meta from pipeline.detection_runs where version=%s and state='completed' "
            "order by completed_at desc,id desc limit 1",
            (version,),
        ).fetchone()
        if latest is None:
            return
        backlog = conn.execute(
            "select r.id,r.meta from pipeline.detection_runs r "
            "join pipeline.detection_insights lab on lab.run_id=r.id and lab.kind='model_lab' "
            "where r.version=%s and r.state='completed' and r.id<>%s "
            "and not exists(select 1 from pipeline.detection_insights i "
            "where i.run_id=r.id and i.kind='rootcause') "
            "order by r.completed_at,r.id limit 1",
            (version, latest["id"]),
        ).fetchone()
    publish_insights(store, lease, stop, latest, KINDS)
    if backlog and not stop.is_set():
        publish_insights(store, lease, stop, backlog, ("rootcause",))


def publish_insights(store, lease, stop, run, requested):
    run_id = run["id"]
    with store.connection() as conn:
        existing = {
            row["kind"]
            for row in conn.execute(
                "select kind from pipeline.detection_insights where run_id=%s", (run_id,)
            )
        }
        pending = [kind for kind in requested if kind not in existing]
        if not pending:
            return
        rows = conn.execute(
            "select payload from pipeline.detection_days where run_id=%s order by day,merchant_id",
            (run_id,),
        ).fetchall()
    if not rows:
        return
    daily = score_frame([row["payload"] for row in rows])
    for kind in pending:
        if stop.is_set():
            break
        try:
            if kind == "rootcause":
                if daily.merchant_id.nunique() < 5:
                    payload = {"unavailable": True}
                else:
                    threshold = ((run["meta"] or {}).get("thresholds") or {}).get("open")
                    payload = build_rootcause(daily, threshold=threshold)
            else:
                if daily.date.nunique() < 22:
                    continue
                payload = build_forecast(
                    run_forecast(daily, kind.removeprefix("forecast_"), live=True)
                )
            # The same session owns the lease and publishes. A dropped lease cannot publish.
            if stop.is_set():
                return
            lease.execute(
                "insert into pipeline.detection_insights(run_id,kind,payload) values (%s,%s,%s) "
                "on conflict (run_id,kind) do nothing",
                (run_id, kind, Jsonb(json_safe(payload))),
            )
        except Exception as exc:
            if lease.closed or lease.broken:
                raise
            logger.warning("Insight %s will retry (%s)", kind, type(exc).__name__)


def run(settings):
    stop = threading.Event()
    for signum in (signal.SIGTERM, signal.SIGINT):
        signal.signal(signum, lambda *_: stop.set())
    store = Store(settings.database_url).open()
    try:
        with psycopg.connect(settings.database_url, autocommit=True) as lease:
            if not lease.execute(
                "select pg_try_advisory_lock(hashtextextended(%s,0))",
                (f"insights-{settings.version}",),
            ).fetchone()[0]:
                return
            while not stop.is_set():
                cycle(store, settings.version, lease, stop)
                stop.wait(settings.detection_interval_seconds)
    finally:
        store.close()
