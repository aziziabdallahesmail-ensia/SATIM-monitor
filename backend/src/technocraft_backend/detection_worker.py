"""Durable, calendar-driven detection supervisor. CDC and HTTP stay lightweight."""

import logging
import os
import pickle
import signal
import subprocess
import sys
import tempfile
import threading
import time
import uuid
from contextlib import nullcontext
from pathlib import Path

import psycopg
from psycopg.types.json import Jsonb

from . import alerts
from .db import Store
from .detection_features import DetectionFeatures
from .detection_inputs import (
    CONTRACT,
    code_signature,
    completed_day,
    digest,
    prepare,
    source_snapshot,
)

logger = logging.getLogger(__name__)


def worker_group(version):
    return f"detection-{version}"


class ModelTimeout(TimeoutError):
    pass


def execute(inputs, run_id, lease=None, stop=None, *, timeout=900, termination_grace=10):
    """A child cannot mutate the supervisor's ML configuration or artifact files."""
    if stop and stop.is_set():
        raise InterruptedError("Detection stopping")
    with tempfile.TemporaryDirectory(prefix="technocraft-detection-") as directory:
        source, target = Path(directory) / "inputs.pkl", Path(directory) / "results.pkl"
        with source.open("wb") as file:
            pickle.dump(inputs, file)
        env = {
            **os.environ,
            "OMP_NUM_THREADS": "1",
            "OPENBLAS_NUM_THREADS": "1",
            "NUMBA_NUM_THREADS": "1",
        }
        with (Path(directory) / "model.log").open("w+") as output:
            process = subprocess.Popen(
                [
                    sys.executable,
                    "-m",
                    "technocraft_backend.detection_job",
                    str(source),
                    str(target),
                    str(run_id),
                ],
                env=env,
                stdout=output,
                stderr=output,
            )
            deadline = time.monotonic() + timeout
            try:
                while process.poll() is None:
                    if time.monotonic() >= deadline:
                        raise ModelTimeout("Detection model exceeded its time limit")
                    if stop and stop.wait(1):
                        raise InterruptedError("Detection stopping")
                    if not stop:
                        try:
                            process.wait(timeout=1)
                        except subprocess.TimeoutExpired:
                            pass
                    if lease is not None:
                        lease.execute("select 1")
                if process.returncode:
                    # Do not publish arbitrary model logs or source values as error messages.
                    raise RuntimeError("Detection model process failed")
                with target.open("rb") as file:
                    return pickle.load(file)
            finally:
                if process.poll() is None:
                    process.terminate()
                    try:
                        process.wait(timeout=termination_grace)
                    except subprocess.TimeoutExpired:
                        process.kill()
                        process.wait()


def save_result(store, run_id, revision, coverage, result, *, lease=None):
    """Results, episodes and completed revision become visible in one transaction."""
    with store.connection() if lease is None else nullcontext(lease) as conn, conn.transaction():
        with conn.cursor() as cur:
            cur.executemany(
                "insert into pipeline.detection_days(run_id,merchant_id,day,payload) "
                "values (%s,%s,%s,%s)",
                [(run_id, r["merchant_id"], r["date_str"], Jsonb(r)) for r in result["days"]],
            )
            cur.executemany(
                "insert into pipeline.detection_coverage(run_id,source_id,state,merchant_id,day) "
                "values (%s,%s,%s,%s,%s)",
                [
                    (run_id, r["source_id"], r["state"], r["merchant_id"], r["day"])
                    for r in coverage
                ],
            )
            for episode in result["episodes"]:
                p = episode["payload"]
                cur.execute(
                    "insert into pipeline.detection_episodes "
                    "(id,run_id,merchant_id,start_date,end_date,score,payload,explanation,facts) "
                    "values (%s,%s,%s,%s,%s,%s,%s,%s,%s)",
                    (
                        p["id"],
                        run_id,
                        p["merchant_id"],
                        p["period"]["start_date"],
                        p["period"]["end_date"],
                        p["score"],
                        Jsonb(p),
                        Jsonb(episode["explanation"]),
                        Jsonb(episode["facts"]),
                    ),
                )
            cur.executemany(
                "insert into pipeline.detection_insights(run_id, kind, payload) values (%s,%s,%s)",
                [
                    (run_id, kind, Jsonb(payload))
                    for kind, payload in result.get("insights", {}).items()
                ],
            )
            cur.execute(
                "update pipeline.detection_runs set state='completed',completed_at=now(),meta=%s "
                "where id=%s and state='running' returning version",
                (Jsonb(result["meta"]), run_id),
            )
            row = cur.fetchone()
            if row is None:
                raise ValueError("Run is not active")
            version = row["version"] if isinstance(row, dict) else row[0]
            cur.execute(
                "update pipeline.detection_revisions set "
                "completed_revision=greatest(completed_revision,%s) where version=%s",
                (revision, version),
            )


def completed_run_without_changes(conn, version, cutoff, signature):
    return conn.execute(
        """
        select r.id from pipeline.detection_runs r
        join pipeline.detection_references ref on ref.version=r.version
        where r.version=%s and r.state='completed' and r.cutoff=%s
        and r.lineage->>'code_signature'=%s
        and r.lineage->>'source_mutation'=(select revision::text
                                           from pipeline.source_mutations where id)
        and not exists (
            select from public.training_transactions t
            join pipeline.detection_receipts receipt on receipt.source_id=t.id
                and receipt.version=r.version
            where t.source_split='live' and t.transaction_date>=ref.cutoff+1
            and t.transaction_date<r.cutoff+1
            and not exists(select from pipeline.detection_coverage c
                           where c.run_id=r.id and c.source_id=t.id)
        )
        order by r.completed_at desc,r.id desc limit 1
        """,
        (version, cutoff, signature),
    ).fetchone()


def cycle(settings, store, features, *, lease=None, stop=None, now=None, evaluator=execute):
    def check_stop():
        if stop and stop.is_set():
            raise InterruptedError("Detection stopping")

    check_stop()
    cutoff = completed_day(now, settings.detection_grace_seconds)
    signature = code_signature()
    if settings.detection_fast_path_enabled:
        with store.connection() as conn:
            previous = completed_run_without_changes(conn, settings.version, cutoff, signature)
        if previous:
            return {"state": "unchanged", "run_id": str(previous["id"])}
    source = source_snapshot(store, settings.version)
    if source is None:
        return {"state": "catching_up"}
    rows, reference, revision = source
    if cutoff < reference["cutoff"]:
        return {"state": "awaiting_day_close"}
    lineage = {
        "contract": CONTRACT,
        "reference_checksum": reference["checksum"],
        "label_checksum": digest(reference["labels"]),
        "training_cutoff": reference["cutoff"].isoformat(),
        "revision": revision,
        "cutoff": cutoff.isoformat(),
        "code_signature": signature,
        "source_mutation": reference["source_mutation"],
    }
    eligible = [
        row["id"]
        for row in rows
        if row["source_split"] == "live"
        and row["transaction_date"]
        and reference["cutoff"] < row["transaction_date"].date() <= cutoff
    ]
    # Open-day receipts advance CDC without changing the data eligible for scoring.
    fingerprint = digest(
        {key: value for key, value in lineage.items() if key != "revision"}
        | {"eligible_source_ids": eligible}
    )
    with store.connection() as conn:
        previous = conn.execute(
            "select id from pipeline.detection_runs where version=%s "
            "and state='completed' and fingerprint=%s order by completed_at desc limit 1",
            (settings.version, fingerprint),
        ).fetchone()
    if previous:
        return {"state": "unchanged", "run_id": str(previous["id"])}
    check_stop()
    tx, days, labels, reports, coverage = prepare(rows, reference, cutoff)
    check_stop()
    run_id = uuid.uuid4()
    with store.connection() as conn:
        conn.execute(
            "insert into "
            "pipeline.detection_runs(id,version,revision,cutoff,fingerprint,state,lineage) "
            "values (%s,%s,%s,%s,%s,'running',%s)",
            (run_id, settings.version, revision, cutoff, fingerprint, Jsonb(lineage)),
        )
    try:
        options = {"stop": stop} if stop is not None else {}
        entities = features.publish(run_id, tx, days, **options)
        check_stop()
        # These are the actual inference inputs, not a validation-only Feast lookup.
        from .ml.pipeline.inputs import ModelInputs

        inputs = ModelInputs(
            features.historical("transaction", entities["transaction"], **options),
            features.historical("day", entities["day"], **options),
            labels,
            cleaning=reports,
            lineage=lineage,
        )
        if evaluator is execute:
            result = execute(
                inputs,
                run_id,
                lease,
                stop,
                timeout=settings.detection_model_timeout_seconds,
                termination_grace=settings.detection_termination_grace_seconds,
            )
        else:
            result = evaluator(inputs, run_id, lease, stop)
        check_stop()
        if lease is not None:
            lease.execute("select 1")
        save_result(store, run_id, revision, coverage, result, lease=lease)
        return {"state": "completed", "run_id": str(run_id), "cutoff": cutoff.isoformat()}
    except BaseException as exc:
        with store.connection() as conn:
            conn.execute(
                "update pipeline.detection_runs set state='failed',error_code=%s "
                "where id=%s and state='running'",
                (type(exc).__name__, run_id),
            )
        raise


def notify(settings, store):
    """Email administrators about new critical episodes. Never interrupts detection."""
    try:
        outcome = alerts.dispatch(settings, store)
        if outcome["sent"] or outcome["failed"]:
            logger.info("Critical alerts: %s sent, %s failed", outcome["sent"], outcome["failed"])
        elif outcome["state"] in ("no_recipients", "mail_not_configured"):
            logger.warning("%s critical alert(s) waiting: %s", outcome["pending"], outcome["state"])
    except Exception as exc:
        logger.warning("Critical alerts unavailable (%s); payload omitted", type(exc).__name__)


def run(settings, *, once=False):
    stop = threading.Event()
    if not once:
        for signum in (signal.SIGTERM, signal.SIGINT):
            signal.signal(signum, lambda *_: stop.set())
    store = Store(settings.database_url).open()
    group = worker_group(settings.version)
    state = {"value": "running", "retries": 0, "error": None}

    def heartbeat():
        while not stop.wait(10):
            try:
                store.heartbeat(
                    group, settings.version, state["value"], state["retries"], state["error"]
                )
            except Exception:
                logger.warning("Detection heartbeat unavailable; payload omitted")

    thread = None
    has_lease = False
    try:
        with psycopg.connect(settings.database_url, autocommit=True) as lease:
            if not lease.execute(
                "select pg_try_advisory_lock(hashtextextended(%s,0))", (group,)
            ).fetchone()[0]:
                return {"state": "already_running"}
            has_lease = True
            with store.connection() as conn:
                conn.execute(
                    "update pipeline.detection_runs set state='failed',error_code='InterruptedRun' "
                    "where version=%s and state='running'",
                    (settings.version,),
                )
            features = DetectionFeatures(store, settings.version)
            store.heartbeat(group, settings.version, "running")
            thread = threading.Thread(target=heartbeat, daemon=True)
            thread.start()
            while not stop.is_set():
                try:
                    lease.execute("select 1")
                    state["value"] = "running"
                    result = cycle(settings, store, features, lease=lease, stop=stop)
                    state.update(value=result["state"], retries=0, error=None)
                    logger.info("Detection cycle %s", result["state"])
                    notify(settings, store)
                except Exception as exc:
                    state.update(
                        value="retrying", retries=state["retries"] + 1, error=type(exc).__name__
                    )
                    # A dead session cannot regain its advisory lease. Exit so Compose
                    # starts a new supervisor instead of retrying a broken connection.
                    if once or lease.closed or lease.broken:
                        raise
                    logger.warning(
                        "Detection cycle failed (%s); payload omitted", type(exc).__name__
                    )
                store.heartbeat(
                    group, settings.version, state["value"], state["retries"], state["error"]
                )
                if once:
                    return result
                stop.wait(
                    min(60, 2 ** min(state["retries"], 6))
                    if state["error"]
                    else settings.detection_interval_seconds
                )
    finally:
        stop.set()
        if thread:
            thread.join(timeout=12)
        if has_lease:
            try:
                store.heartbeat(group, settings.version, "stopped")
            except Exception:
                logger.warning("Detection shutdown heartbeat unavailable; payload omitted")
        store.close()
