"""Replay safety, isolated control surface, and atomic PostgreSQL checkpoints."""

import csv
from dataclasses import replace
from datetime import date
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from psycopg.types.json import Jsonb

from technocraft_backend.api import create_app
from technocraft_backend.config import Settings
from technocraft_backend.db import DATA_DIR, ROOT
from technocraft_backend.simulation_input import FIELDS, load_input, validate_delays
from technocraft_backend.simulation_runner import insert_row


def test_official_replay_is_ordered_and_days_are_complete():
    all_rows, checksum = load_input(DATA_DIR / "X_test_transactions.csv")
    selected, selected_checksum = load_input(DATA_DIR / "X_test_transactions.csv", 2)
    assert checksum == selected_checksum
    assert selected == [
        r for r in all_rows if (r["stamp"].date() - all_rows[0]["stamp"].date()).days < 2
    ]
    assert len(selected) < len(all_rows)
    assert selected[-1]["stamp"] < all_rows[len(selected)]["stamp"]


@pytest.mark.parametrize("low,high", [(-1, 1), (2, 1), (0, float("inf")), (float("nan"), 1)])
def test_invalid_delays(low, high):
    with pytest.raises(ValueError):
        validate_delays(low, high)


def test_bad_csv_is_rejected_without_exposing_values(tmp_path):
    path = tmp_path / "input.csv"
    with path.open("w", newline="") as file:
        writer = csv.DictWriter(file, fieldnames=FIELDS)
        writer.writeheader()
        writer.writerow(dict.fromkeys(FIELDS, "private-card-value"))
    with pytest.raises(ValueError, match="CSV data row 1") as error:
        load_input(path)
    assert "private-card-value" not in str(error.value)


def test_replay_exposes_authenticated_main_routes_and_blocks_external_actions():
    settings = Settings(
        database_url="postgresql://unused/unused", api_token="simulation-test-token"
    )
    store = SimpleNamespace(pool=SimpleNamespace(conninfo=settings.database_url))
    with TestClient(create_app(settings, store=store)) as client:
        assert client.get("/simulation/info").status_code == 404
    with TestClient(create_app(replace(settings, simulation_id="test"), store=store)) as client:
        assert client.get("/simulation/info").json() == {"enabled": True, "run_id": "test"}
        assert client.get("/simulation/status").status_code == 401
        assert client.post("/simulation/control", json={"action": "start"}).status_code == 401
        for path in (
            "/ops/overview",
            "/forecast",
            "/insights/status",
            "/anomalies/1/xai",
            "/model",
            "/live/status",
        ):
            assert client.get(path).status_code == 401
        assert client.get("/alerts/status").status_code == 404
        assert client.post("/assistant/ask", json={}).status_code == 404


@pytest.fixture
def simulation_db(store):
    with store.connection() as conn:
        conn.execute("drop schema if exists simulation cascade")
        conn.execute((ROOT / "db/simulation.sql").read_text(), prepare=False)
        conn.execute(
            "insert into simulation.run(id,phase,config) values ('test','ready',%s)",
            (Jsonb({"first_day": "2026-10-25", "total": 1}),),
        )
    yield store
    with store.connection() as conn:
        conn.execute("drop schema simulation cascade")


def test_atomic_checkpoint_reconciles_retry_and_preserves_raw_fields(simulation_db):
    store = simulation_db
    rows, _ = load_input(DATA_DIR / "X_test_transactions.csv", 1)
    source_id = insert_row(store, "test", rows[0])
    assert insert_row(store, "test", rows[0]) == source_id
    with store.connection() as conn:
        assert (
            conn.execute("select count(*) as n from public.training_transactions").fetchone()["n"]
            == 1
        )
        source = conn.execute(
            "select * from public.training_transactions where id=%s", (source_id,)
        ).fetchone()
        assert source["source_split"] == "live"
        assert source["transaction_date"] == rows[0]["stamp"]
        assert source["amount"] == rows[0]["decimal"]
        assert conn.execute("select cursor from simulation.run").fetchone()["cursor"] == 1


def test_control_transitions_and_transaction_privacy(simulation_db):
    store = simulation_db
    rows, _ = load_input(DATA_DIR / "X_test_transactions.csv", 1)
    insert_row(store, "test", rows[0])
    settings = Settings(
        database_url=store.pool.conninfo,
        api_token="simulation-test-token",
        simulation_id="test",
        detection_results_source="database",
    )
    with TestClient(create_app(settings, store=store)) as client:
        client.headers["Authorization"] = "Bearer simulation-test-token"
        assert client.post("/simulation/control", json={"action": "pause"}).status_code == 409
        for _ in range(2):
            assert client.post("/simulation/control", json={"action": "start"}).status_code == 200
        status = client.get("/simulation/status")
        assert status.status_code == 200
        assert status.json()["counts"]["awaiting_cdc"] == 1
        response = client.get("/simulation/transactions")
        assert response.status_code == 200
        assert rows[0]["masked_pan"] not in response.text
        assert "masked_pan" not in response.text
        assert client.get("/simulation/overview").status_code == 200
        assert client.get("/simulation/merchant-days").status_code == 200
        with store.connection() as conn:
            conn.execute("update simulation.run set phase='streaming',requested=''")
        assert client.post("/simulation/control", json={"action": "pause"}).status_code == 200
        with store.connection() as conn:
            conn.execute("update simulation.run set phase='paused'")
        assert client.post("/simulation/control", json={"action": "resume"}).status_code == 200
        assert client.post("/simulation/control", json={"action": "stop"}).status_code == 200
        assert client.post("/simulation/control", json={"action": "resume"}).status_code == 409
        assert client.post("/simulation/control", json={"action": "end"}).status_code == 200
        assert (
            client.post("/simulation/control", json={"action": "start"}).json()["requested"]
            == "end"
        )


def test_simulation_cutoff_uses_replay_state(simulation_db):
    from technocraft_backend.analytics import AnalyticsDatabase
    from technocraft_backend.detection_results import target_day

    with simulation_db.connection() as conn:
        conn.execute("update simulation.run set target_cutoff='2026-10-25'")
    database = AnalyticsDatabase(simulation_db.pool.conninfo)
    try:
        with database.session() as session:
            settings = Settings(database_url="unused", api_token="unused", simulation_id="test")
            assert target_day(session, settings) == date(2026, 10, 25)
    finally:
        database.close()


def test_invalid_insert_rolls_back_source_and_checkpoint(simulation_db):
    rows, _ = load_input(DATA_DIR / "X_test_transactions.csv", 1)
    import psycopg

    with pytest.raises(psycopg.Error):
        insert_row(simulation_db, "test", {**rows[0], "merchant_id": None})
    with simulation_db.connection() as conn:
        assert conn.execute("select cursor from simulation.run").fetchone()["cursor"] == 0
        assert (
            conn.execute("select count(*) as n from simulation.inserted_rows").fetchone()["n"] == 0
        )
        assert (
            conn.execute("select count(*) as n from public.training_transactions").fetchone()["n"]
            == 0
        )


def test_launcher_never_inherits_main_application_configuration(monkeypatch):
    import importlib.util

    spec = importlib.util.spec_from_file_location(
        "sim_launcher", ROOT / "scripts/simulate_stream.py"
    )
    launcher = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(launcher)
    for key in (
        "DATABASE_URL",
        "SIMULATION_PASSWORD",
        "SMTP_PASSWORD",
        "API_TOKEN",
        "COMPOSE_FILE",
    ):
        monkeypatch.setenv(key, "must-not-inherit")
    assert "must-not-inherit" not in launcher.docker_env().values()
    with pytest.raises(ValueError, match="Invalid simulation run ID"):
        launcher.cleanup("technocraft")


def test_cancelled_detection_never_starts_another_subprocess(monkeypatch):
    import threading

    from technocraft_backend.detection_worker import execute

    stop = threading.Event()
    stop.set()
    monkeypatch.setattr(
        "subprocess.Popen", lambda *_args, **_kwargs: pytest.fail("Spawned after Stop")
    )
    with pytest.raises(InterruptedError):
        execute(None, "unused", stop=stop)


def test_cancelled_feature_retrieval_never_starts_a_query():
    import threading

    import pandas as pd

    from technocraft_backend.detection_features import DetectionFeatures

    stop = threading.Event()
    stop.set()
    features = object.__new__(DetectionFeatures)
    features.views = {"transaction": SimpleNamespace(name="unused")}
    with pytest.raises(InterruptedError):
        features.historical("transaction", pd.DataFrame({"row_key": ["unused"]}), stop=stop)
