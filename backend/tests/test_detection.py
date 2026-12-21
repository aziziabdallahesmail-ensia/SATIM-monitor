"""Live model contract, actual Feast roundtrip, durable scheduling and API regression tests."""

import uuid
from datetime import UTC, datetime, timedelta

import numpy as np
import pandas as pd
import pytest
from psycopg.types.json import Jsonb
from test_pipeline import RecordingFeatures, message

from technocraft_backend.cli import load_data
from technocraft_backend.config import Settings
from technocraft_backend.db import DATA_DIR
from technocraft_backend.detection_features import DetectionFeatures
from technocraft_backend.detection_inputs import (
    DAY_TYPES,
    TX_TYPES,
    completed_day,
    prepare,
    restore,
    source_snapshot,
)
from technocraft_backend.detection_worker import cycle, execute
from technocraft_backend.feature_store import Features
from technocraft_backend.ml.pipeline.cleaning import clean_transactions, load_all
from technocraft_backend.ml.pipeline.features import daily_table
from technocraft_backend.ml.pipeline.inputs import ModelInputs
from technocraft_backend.pipeline import Pipeline


def test_algiers_day_close_grace():
    assert str(completed_day(datetime(2026, 11, 26, 23, 4, tzinfo=UTC))) == "2026-11-25"
    assert str(completed_day(datetime(2026, 11, 26, 23, 5, tzinfo=UTC))) == "2026-11-26"


def test_snapshot_transport_preserves_mixed_subsecond_timestamps():
    frame = pd.DataFrame({"ts": ["2026-11-26T12:00:00", "2026-11-26T12:00:00.123456"]})
    result = restore(frame, {"ts": "object"})
    assert result.ts.iloc[1].microsecond == 123456
    assert result.ts.iloc[0] == pd.Timestamp("2026-11-26 12:00:00")


def test_cleaner_transport_metadata_does_not_change_dedup_or_values(training_rows):
    raw = pd.DataFrame(training_rows[:90] + [training_rows[0]]).replace({"": np.nan})
    raw["amount"] = raw.amount.astype(float)
    legacy, _ = clean_transactions(raw, "train")
    adapted, _ = clean_transactions(raw, "train", source_ids=list(range(len(raw))))
    pd.testing.assert_frame_equal(legacy, adapted.drop(columns="source_id"))
    assert 90 not in adapted.source_id.values
    adapted["split"] = "train"
    extended = daily_table(adapted, end_date=adapted.date.max() + pd.Timedelta(days=1))
    silent = extended[extended.date == extended.date.max()]
    assert silent.n_tx.eq(0).all() and silent.max_gap_h.eq(24).all()
    assert silent.ticket_median.isna().all()


@pytest.fixture
def detection_store(store):
    load_data(store, DATA_DIR)
    with store.connection() as conn:
        conn.execute(
            "insert into pipeline.detection_receipts(version,source_id) select "
            "'v1',id from public.training_transactions"
        )
        conn.execute(
            "insert into pipeline.labels select "
            "merchant_id,date,is_anomaly,anomaly_type from public.training_labels"
        )
        conn.execute("insert into pipeline.detection_revisions(version,revision) values ('v1',1)")
    Features(store.pool.conninfo, store.artifact("v1"), initialize=True)
    features = DetectionFeatures(store, "v1", initialize=True)
    store.secure_feature_tables()
    return store, features


def new_run(store, lineage=None):
    run_id = uuid.uuid4()
    with store.connection() as conn:
        conn.execute(
            "insert into "
            "pipeline.detection_runs(id,version,revision,cutoff,fingerprint,state,lineage) "
            "values (%s,'v1',1,'2026-10-24',%s,'running',%s)",
            (run_id, str(run_id), Jsonb(lineage or {})),
        )
    return run_id


@pytest.mark.integration
def test_official_training_contract_matches_model_and_feast(detection_store):
    store, features = detection_store
    rows, reference, _ = source_snapshot(store, "v1")
    tx, days, labels, _, coverage = prepare(rows, reference, reference["cutoff"])
    original, original_labels, _, _ = load_all()
    original = original[original.split == "train"].reset_index(drop=True)
    expected_days = daily_table(original)
    pd.testing.assert_frame_equal(days, expected_days)
    pd.testing.assert_frame_equal(tx, original[list(TX_TYPES)])
    pd.testing.assert_frame_equal(
        labels, original_labels.sort_values(["merchant_id", "date"]).reset_index(drop=True)
    )
    run_id = new_run(store)
    entities = features.publish(run_id, tx, days)
    actual_days = features.historical("day", entities["day"])
    actual_tx = features.historical("transaction", entities["transaction"])
    pd.testing.assert_frame_equal(actual_days, days[list(DAY_TYPES)])
    pd.testing.assert_frame_equal(actual_tx, tx)
    assert len([r for r in coverage if r["state"] == "excluded_model_input"]) > 0
    with store.connection() as conn:
        private = conn.execute(
            "select payload::text from feast_offline.detection_features_v1 limit 1"
        ).fetchone()["payload"]
        assert all(key not in private for key in ("masked_pan", "card_token", "issuer_group"))
        conn.execute(
            "delete from feast_offline.detection_features_v1 where row_key=%s",
            (entities["day"].row_key.iloc[0],),
        )
    with pytest.raises(ValueError, match="Incomplete"):
        features.historical("day", entities["day"].iloc[:1])


@pytest.mark.integration
def test_live_coverage_freezes_training_and_preserves_cleaner_semantics(detection_store):
    store, _ = detection_store
    rows, reference, _ = source_snapshot(store, "v1")
    base = rows[0]
    cutoff = reference["cutoff"] + timedelta(days=2)
    missing = dict(
        base,
        id=90001,
        source_split="live",
        transaction_date=datetime.combine(cutoff, datetime.min.time()),
        amount=None,
    )
    negative = dict(missing, id=90002, amount=-50, transaction_status="Declined")
    arrivals = [
        missing,
        negative,
        dict(missing, id=90003, transaction_date=base["transaction_date"]),
        dict(missing, id=90004, transaction_date=missing["transaction_date"] + timedelta(days=1)),
        dict(missing, id=90005, source_split="test"),
        dict(missing, id=90006, transaction_status="Other"),
    ]
    tx, days, _, _, coverage = prepare(rows + arrivals, reference, cutoff)
    states = {r["source_id"]: r["state"] for r in coverage}
    assert states[90001] == states[90002] == "evaluated"
    assert states[90003] == "reference_update_required"
    assert states[90004] == "awaiting_day_close"
    assert states[90005] == "evaluation_only"
    assert states[90006] == "excluded_model_input"
    live = tx[tx.split == "test"]
    assert live.amount.isna().sum() == 1 and live.amount.max() == 50
    assert days[days.date == pd.Timestamp(cutoff - timedelta(days=1))].n_tx.eq(0).all()


@pytest.mark.integration
def test_replayed_and_operationally_rejected_inputs_have_durable_receipts(store, artifact, row):
    pipeline = Pipeline(store, artifact, RecordingFeatures())
    invalid = dict(row, merchant_id="", transaction_status="Accepted")
    pipeline.process([message(invalid)])
    pipeline.process([message(invalid)])
    with store.connection() as conn:
        assert (
            conn.execute("select state from pipeline.transaction_results").fetchone()["state"]
            == "quarantined"
        )
        assert (
            conn.execute("select revision from pipeline.detection_revisions").fetchone()["revision"]
            == 1
        )
        assert (
            conn.execute("select count(*) as n from pipeline.detection_receipts").fetchone()["n"]
            == 1
        )


@pytest.mark.integration
def test_calendar_scheduler_skips_unchanged_retries_failure_and_retains_new_revision(
    detection_store,
    monkeypatch,
):
    monkeypatch.setattr("technocraft_backend.detection_worker.code_signature", lambda: "test-code")
    store, features = detection_store
    settings = Settings(store.pool.conninfo, "private-detection-test-token")

    def receipt(day):
        with store.connection() as conn:
            source = conn.execute(
                "insert into public.training_transactions (merchant_id,masked_pan,transaction_date,"
                "amount,payment_channel,transaction_status,merchant_category) "
                "select merchant_id,masked_pan,%s,amount,payment_channel,transaction_status,"
                "merchant_category from public.training_transactions where id=1 returning id",
                (day,),
            ).fetchone()
            conn.execute(
                "insert into pipeline.detection_receipts values ('v1',%s)", (source["id"],)
            )
            conn.execute(
                "update pipeline.detection_revisions set revision=revision+1 where version='v1'"
            )

    def evaluator(*_):
        receipt(datetime(2026, 10, 25, 9))
        return {"days": [], "episodes": [], "meta": {}}

    clock = datetime(2026, 10, 26, 12, tzinfo=UTC)
    first = cycle(settings, store, features, now=clock, evaluator=evaluator)
    assert first["state"] == "completed"
    with store.connection() as conn:
        rev = conn.execute("select * from pipeline.detection_revisions").fetchone()
        assert rev["revision"] > rev["completed_revision"]
    second = cycle(
        settings,
        store,
        features,
        now=clock,
        evaluator=lambda *_: {"days": [], "episodes": [], "meta": {}},
    )
    assert second["run_id"] != first["run_id"]
    receipt(datetime(2026, 10, 26, 9))
    assert cycle(settings, store, features, now=clock)["state"] == "unchanged"

    def failure(*_):
        raise RuntimeError("simulated failure")

    with pytest.raises(RuntimeError):
        cycle(settings, store, features, now=clock + timedelta(days=1), evaluator=failure)
    with store.connection() as conn:
        assert (
            conn.execute(
                "select count(*) as n from pipeline.detection_runs where state='completed'"
            ).fetchone()["n"]
            == 2
        )
        assert (
            conn.execute(
                "select count(*) as n from pipeline.detection_runs where state='failed'"
            ).fetchone()["n"]
            == 1
        )
    third = cycle(
        settings,
        store,
        features,
        now=clock + timedelta(days=1),
        evaluator=lambda *_: {"days": [], "episodes": [], "meta": {}},
    )
    assert third["state"] == "completed"


@pytest.mark.integration
@pytest.mark.detection
def test_exact_model_prediction_parity_through_feast(detection_store):
    """Official test data stays inside this disposable offline store, never live sources."""
    pytest.importorskip("torch")
    store, features = detection_store
    tx, labels, template, reports = load_all()
    days = daily_table(tx)
    lineage = {
        "training_cutoff": days.loc[days.split == "train", "date_str"].max(),
        "cutoff": days.date_str.max(),
    }
    run_id = new_run(store, lineage)
    entities = features.publish(run_id, tx[list(TX_TYPES)], days)
    historical = ModelInputs(
        features.historical("transaction", entities["transaction"]),
        features.historical("day", entities["day"]),
        labels,
        template,
        reports,
        lineage,
    )
    before = (DATA_DIR.parent / "backend/outputs/y_pred_anomalies.csv").read_bytes()
    expected = execute(None, str(run_id))  # original CSV-loading and aggregation path
    actual = execute(historical, str(run_id))
    assert len(expected["days"]) == len(actual["days"])
    left, right = pd.DataFrame(expected["days"]), pd.DataFrame(actual["days"])
    for column in ("merchant_id", "date_str", "is_anomaly", "episode_id", "signal", "criticality"):
        pd.testing.assert_series_equal(left[column], right[column])
    np.testing.assert_allclose(left.anomaly_score, right.anomaly_score, rtol=0, atol=1e-9)
    assert expected["episodes"] == actual["episodes"]
    assert before == (DATA_DIR.parent / "backend/outputs/y_pred_anomalies.csv").read_bytes()


@pytest.mark.integration
def test_live_api_results_are_atomic_versioned_and_never_csv_fallback(detection_store, monkeypatch):
    from fastapi.testclient import TestClient

    from technocraft_backend import detection_results
    from technocraft_backend.api import create_app
    from technocraft_backend.detection_worker import save_result

    store, _ = detection_store
    settings = Settings(
        store.pool.conninfo, "private-detection-test-token", detection_results_source="database"
    )
    monkeypatch.setattr(
        detection_results, "completed_day", lambda **_: datetime(2026, 10, 24).date()
    )
    rows, _, _ = source_snapshot(store, "v1")
    source = rows[0]
    merchant = source["merchant_id"]
    with TestClient(create_app(settings, store=store, features=RecordingFeatures())) as client:
        assert client.get("/detection/status").status_code == 401
        client.headers["Authorization"] = f"Bearer {settings.api_token}"
        assert client.get("/anomalies").json()["availability"] == "not_configured"
        run_id = new_run(store)
        episode_id = f"{run_id}:EP-0001"
        payload = {
            "id": episode_id,
            "merchant_id": merchant,
            "period": {"start_date": "2026-09-01", "end_date": "2026-09-01"},
            "anomaly_type": "INTERRUPTION",
            "score": 0.9,
            "criticality": "critical",
            "run_id": str(run_id),
            "cutoff": "2026-10-24",
            "source_split": "train",
        }
        explanation = {
            "affected_indicator": "Transactions",
            "observed_value": "0",
            "reference_value": "10",
            "contributing_factors": [],
            "explanation": "No activity during the completed day.",
        }
        coverage = [
            {
                "source_id": source["id"],
                "state": "evaluated",
                "merchant_id": merchant,
                "day": "2026-09-01",
            }
        ]
        result = {
            "days": [
                {
                    "merchant_id": merchant,
                    "date_str": "2026-09-01",
                    "anomaly_score": 90.0,
                    "is_anomaly": 1,
                    "episode_id": episode_id,
                }
            ],
            "episodes": [{"payload": payload, "explanation": explanation, "facts": {}}],
            "meta": {},
        }
        assert client.get("/anomalies").json()["availability"] == "not_configured"
        save_result(store, run_id, 1, coverage, result)
        store.heartbeat("detection-v1", "v1", "unchanged")
        data = client.get("/anomalies").json()
        assert data["availability"] == "available" and data["total"] == 1
        assert data["items"][0]["id"] == episode_id
        assert client.get(f"/anomalies/{episode_id}/explanation").json()["observed_value"] == "0"
        assert client.get(f"/transactions/{source['id']}/detection").json()["state"] == "evaluated"
        assert client.get("/detection/status").json()["state"] == "current"
        assert client.get("/model").json()["submission"] is None
        next_run = new_run(store)
        save_result(store, next_run, 1, [], {"days": [], "episodes": [], "meta": {}})
        assert client.get("/anomalies").json()["total"] == 0
        assert client.get(f"/anomalies/{episode_id}").status_code == 200
        assert client.get("/transactions/999999999/detection").status_code == 404


@pytest.mark.integration
def test_single_supervisor_lease_and_reference_mutation_guard(detection_store):
    import psycopg

    from technocraft_backend.config import UserError
    from technocraft_backend.detection_worker import run

    store, _ = detection_store
    settings = Settings(store.pool.conninfo, "private-detection-test-token")
    with psycopg.connect(store.pool.conninfo, autocommit=True) as lease:
        lease.execute("select pg_advisory_lock(hashtextextended('detection-v1',0))")
        assert run(settings, once=True)["state"] == "already_running"
    source_snapshot(store, "v1")
    with store.connection() as conn:
        conn.execute("update public.training_transactions set amount=amount+1 where id=1")
    with pytest.raises(UserError, match="fixed training reference changed"):
        source_snapshot(store, "v1")


def test_model_child_is_terminated_when_lease_is_lost(monkeypatch):
    import subprocess

    class Process:
        terminated = False

        def poll(self):
            return -15 if self.terminated else None

        def wait(self, timeout):
            if not self.terminated:
                raise subprocess.TimeoutExpired("test-model", timeout)
            return -15

        def terminate(self):
            self.terminated = True

    class Lease:
        def execute(self, *_):
            raise ConnectionError("lost test lease")

    process = Process()
    monkeypatch.setattr(
        "technocraft_backend.detection_worker.subprocess.Popen", lambda *a, **kw: process
    )
    with pytest.raises(ConnectionError):
        execute(None, str(uuid.uuid4()), Lease())
    assert process.terminated


@pytest.mark.integration
def test_dead_supervisor_connection_exits_for_restart(store, monkeypatch):
    import psycopg

    from technocraft_backend.detection_worker import run

    def lost_lease(*args, lease, **kwargs):
        lease.close()
        raise psycopg.OperationalError("lost test lease")

    monkeypatch.setattr("technocraft_backend.detection_worker.DetectionFeatures", lambda *_: None)
    monkeypatch.setattr("technocraft_backend.detection_worker.cycle", lost_lease)
    with pytest.raises(psycopg.OperationalError):
        run(Settings(store.pool.conninfo, "private-detection-test-token"))
