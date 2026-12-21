"""Replay coordinator; imports real CDC/Feast/detection components without copying them."""

import json
import logging
import os
import random
import signal
import threading
import time
from datetime import datetime, timedelta
from datetime import time as daytime
from pathlib import Path
from zoneinfo import ZoneInfo

import psycopg
from psycopg.conninfo import conninfo_to_dict
from psycopg.types.json import Jsonb

from .config import Settings
from .db import ROOT, Store
from .detection_features import DetectionFeatures
from .detection_inputs import source_snapshot
from .detection_worker import cycle
from .intraday import LOCAL_TIME, publish_snapshot
from .monitoring import kafka_lag
from .simulation_input import FIELDS, load_input, validate_delays

logger = logging.getLogger(__name__)


class ReplayStopped(Exception):
    pass


def update(store, run_id, **values):
    from psycopg import sql

    with store.connection() as conn:
        conn.execute(
            sql.SQL("update simulation.run set {} where id=%s").format(
                sql.SQL(",").join(sql.SQL("{}=%s").format(sql.Identifier(k)) for k in values)
            ),
            (*values.values(), run_id),
        )


def insert_row(store, run_id, row):
    """Reconcile ambiguous commits through an atomic source/ledger/checkpoint write."""
    with store.connection() as conn:
        existing = conn.execute(
            "select source_id from simulation.inserted_rows where run_id=%s and csv_row=%s",
            (run_id, row["number"]),
        ).fetchone()
        if existing:
            return existing["source_id"]
        source_id = conn.execute(
            "insert into public.training_transactions "
            "(merchant_id,masked_pan,transaction_date,amount,payment_channel,"
            "transaction_status,merchant_category,source_split) "
            "values (%s,%s,%s,%s,%s,%s,%s,'live') returning id",
            tuple(row[f] or None for f in FIELDS),
        ).fetchone()["id"]
        conn.execute(
            "insert into simulation.inserted_rows(run_id,csv_row,source_id) values (%s,%s,%s)",
            (run_id, row["number"], source_id),
        )
        conn.execute(
            "update simulation.run set cursor=%s,event_time=%s,current_day=%s where id=%s",
            (row["number"], row["stamp"], row["stamp"].date(), run_id),
        )
    return source_id


def caught_up(store, settings):
    status = store.status(settings.version)
    if (
        sum(status["records"].values()) != status["source_transactions"]
        or status["source_labels"] != status["ingested_labels"]
        or status["pending_publications"]
    ):
        return False
    with store.connection() as conn:
        pending = conn.execute(
            "select count(*) as n from public.training_transactions t where not exists "
            "(select 1 from pipeline.detection_receipts r where r.source_id=t.id and r.version=%s)",
            (settings.version,),
        ).fetchone()["n"]
    lag = kafka_lag(settings)
    return not pending and lag["state"] == "available" and lag["total"] == 0


def run():
    settings = Settings.from_env()
    if not settings.simulation_id or settings.detection_results_source != "database":
        raise ValueError("Simulation requires an isolated run ID and database detection mode")
    connection = conninfo_to_dict(settings.database_url)
    if connection.get("dbname") != "technocraft_simulation" or connection.get("host") != "postgres":
        raise ValueError("Simulation requires the disposable Compose database")
    config = json.loads(Path(os.environ["SIMULATION_CONFIG"]).read_text())
    rows, checksum = load_input(config["input"], config.get("days"))
    validate_delays(config["min_delay"], config["max_delay"])
    if checksum != config["checksum"]:
        raise ValueError("Replay CSV changed after launcher validation")
    run_id = settings.simulation_id
    store = Store(settings.database_url).open()
    shutdown, model_stop, monitor_stop = (threading.Event() for _ in range(3))
    timed_out = threading.Event()
    scoring_started = [None]
    for signum in (signal.SIGTERM, signal.SIGINT):
        signal.signal(signum, lambda *_: (shutdown.set(), model_stop.set()))

    def state():
        with store.connection() as conn:
            return conn.execute("select * from simulation.run where id=%s", (run_id,)).fetchone()

    def heartbeat():
        while not monitor_stop.wait(1):
            try:
                row = state()
                if row["requested"] in ("stop", "end"):
                    model_stop.set()
                if (
                    scoring_started[0]
                    and time.monotonic() - scoring_started[0] > config["model_timeout"]
                ):
                    timed_out.set()
                    model_stop.set()
                update(store, run_id, heartbeat_at=datetime.now(ZoneInfo("UTC")))
                store.heartbeat(f"detection-{settings.version}", settings.version, row["phase"])
            except Exception:
                # A control monitor failure must cancel inference, not let it run unbounded.
                model_stop.set()
                shutdown.set()

    def control_point(*, allow_pause=True):
        if shutdown.is_set():
            raise ReplayStopped
        row = state()
        if row["requested"] in ("stop", "end"):
            raise ReplayStopped
        if allow_pause and row["requested"] == "pause":
            phase = row["phase"]
            update(store, run_id, phase="paused")
            while True:
                if shutdown.wait(0.1):
                    raise ReplayStopped
                request = state()["requested"]
                if request in ("stop", "end"):
                    raise ReplayStopped
                if request == "resume":
                    # Keep the consumed command: clearing it could erase a concurrent Stop/End.
                    update(store, run_id, phase=phase)
                    break

    def drain(timeout, *, initial=False):
        deadline = time.monotonic() + timeout
        while not caught_up(store, settings):
            if not initial:
                before_control = time.monotonic()
                control_point()
                deadline += time.monotonic() - before_control
            if shutdown.wait(0.25):
                raise ReplayStopped
            if time.monotonic() > deadline:
                raise TimeoutError("IngestionBarrierTimeout")

    def score_intraday(checkpoint):
        drain(config["barrier_timeout"])
        control_point()
        try:
            publish_snapshot(store, settings, now=checkpoint)
        except Exception as exc:
            logger.warning("Replay intraday scoring failed (%s)", type(exc).__name__)

    thread = None
    try:
        with psycopg.connect(settings.database_url, autocommit=True) as lease:
            if not lease.execute(
                "select pg_try_advisory_lock(hashtextextended('simulation-runner',0))"
            ).fetchone()[0]:
                raise RuntimeError("SimulationRunnerAlreadyActive")
            with store.connection() as conn:
                conn.execute((ROOT / "db/simulation.sql").read_text(), prepare=False)
                conn.execute(
                    "insert into simulation.run(id,config) values (%s,%s)", (run_id, Jsonb(config))
                )
            thread = threading.Thread(target=heartbeat, daemon=True)
            thread.start()
            drain(config["initial_timeout"], initial=True)
            source = source_snapshot(store, settings.version)
            if source is None or rows[0]["stamp"].date() <= source[1]["cutoff"]:
                raise ValueError("ReplayMustFollowFrozenTrainingReference")
            update(store, run_id, phase="ready", target_cutoff=source[1]["cutoff"])
            while state()["requested"] != "start":
                control_point(allow_pause=False)
                shutdown.wait(0.1)
            update(
                store,
                run_id,
                phase="streaming",
                started_at=datetime.now().astimezone(),
            )
            rng = random.Random(config["seed"])
            features = DetectionFeatures(store, settings.version)
            index = 0
            day = rows[0]["stamp"].date()
            last_day = rows[-1]["stamp"].date()
            while day <= last_day:
                update(store, run_id, phase="streaming", current_day=day)
                day_start = datetime.combine(day, daytime(), LOCAL_TIME)
                next_hour = day_start + timedelta(hours=1)
                while index < len(rows) and rows[index]["stamp"].date() == day:
                    stamp = rows[index]["stamp"].replace(tzinfo=LOCAL_TIME)
                    while next_hour <= stamp:
                        score_intraday(next_hour)
                        next_hour += timedelta(hours=1)
                    remaining = rng.uniform(config["min_delay"], config["max_delay"])
                    while remaining > 0:
                        control_point()
                        step = min(0.1, remaining)
                        shutdown.wait(step)
                        remaining -= step
                    control_point()
                    # Retry only connection failures; the atomic ledger reconciles commit ambiguity.
                    for attempt in range(3):
                        try:
                            insert_row(store, run_id, rows[index])
                            break
                        except psycopg.OperationalError:
                            if attempt == 2:
                                raise
                            shutdown.wait(0.5)
                            control_point()
                    index += 1
                while next_hour.date() == day:
                    score_intraday(next_hour)
                    next_hour += timedelta(hours=1)
                update(store, run_id, phase="draining")
                drain(config["barrier_timeout"])
                control_point()
                update(store, run_id, phase="scoring", target_cutoff=day)
                now = datetime.combine(
                    day + timedelta(days=1), daytime(), ZoneInfo("Africa/Algiers")
                )
                now += timedelta(seconds=settings.detection_grace_seconds + 1)
                scoring_started[0] = time.monotonic()
                result = cycle(settings, store, features, lease=lease, stop=model_stop, now=now)
                scoring_started[0] = None
                if result["state"] not in ("completed", "unchanged"):
                    raise RuntimeError("DetectionDidNotComplete")
                update(store, run_id, model_run_id=result["run_id"], completed_through=day)
                # A pause requested while scoring takes effect before another day is inserted.
                update(store, run_id, phase="streaming")
                control_point()
                day += timedelta(days=1)
            update(store, run_id, phase="completed", finished_at=datetime.now().astimezone())
    except (ReplayStopped, InterruptedError):
        update(
            store,
            run_id,
            phase="failed" if timed_out.is_set() else "stopped",
            error_code="ModelTimeout" if timed_out.is_set() else None,
        )
    except Exception as exc:
        update(store, run_id, phase="failed", error_code=type(exc).__name__)
    finally:
        # Retain the API/database after completion or stop, until the host ends the session.
        while not shutdown.is_set():
            try:
                if state()["requested"] == "end":
                    break
            except Exception:
                break
            shutdown.wait(0.25)
        monitor_stop.set()
        if thread:
            thread.join(timeout=5)
        store.close()


if __name__ == "__main__":
    run()
