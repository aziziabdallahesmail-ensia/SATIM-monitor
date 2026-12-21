from fastapi.testclient import TestClient
from test_detection import new_run
from test_pipeline import RecordingFeatures, message

from technocraft_backend.api import create_app
from technocraft_backend.config import Settings
from technocraft_backend.detection_worker import save_result
from technocraft_backend.pipeline import Pipeline


def test_dashboard_updates_before_detection_and_retains_run_context(store, artifact, row):
    settings = Settings(store.pool.conninfo, "live-dashboard-test-token")
    features = RecordingFeatures()
    pipeline = Pipeline(store, artifact, features)
    merchant = row["merchant_id"]
    day = "2026-10-24"
    period = {"start_date": day, "end_date": day}
    with TestClient(create_app(settings, store=store, features=features)) as client:
        assert client.get("/live/status").status_code == 401
        client.headers["Authorization"] = f"Bearer {settings.api_token}"
        before = client.get("/ops/overview", params=period)
        assert before.status_code == 200
        assert before.json()["kpis"]["current"]["transactions"] == 0
        assert "pending" in before.json()["situation"]["headline"].lower()

        payment = dict(row, source_split="live", transaction_date=f"{day}T10:00:00")
        pipeline.process([message(payment), message(dict(payment, id=2), offset=1)])
        after = client.get("/ops/overview", params=period)
        assert after.status_code == 200
        data = after.json()
        assert data["kpis"]["current"]["transactions"] == 1
        assert data["daily"][0]["expected"] is None
        assert client.get("/transactions", params=period).json()["total"] == 1
        assert client.get("/live/status").json()["ingestion"]["published"] is not None
        assert client.get("/anomalies").json()["availability"] == "not_configured"

        run_id = new_run(store)
        episode_id = f"{run_id}:EP-0001"
        episode = {
            "id": episode_id,
            "merchant_id": merchant,
            "period": period,
            "anomaly_type": "SPIKE_AMOUNT",
            "score": 0.95,
            "criticality": "critical",
            "source_split": "train",
        }
        result = {
            "days": [
                {
                    "date_str": day,
                    "merchant_id": merchant,
                    "split": "test",
                    "n_tx": 9,
                    "n_acc": 9,
                    "n_dec": 0,
                    "amt_acc": 900,
                    "anomaly_score": 95,
                    "is_anomaly": 1,
                    "episode_id": episode_id,
                    "criticality": "Critical",
                    "signal": "SPIKE_AMOUNT",
                    "health": 70,
                    "evidence": 12,
                    "exp_n_tx": 4,
                }
            ],
            "episodes": [{"payload": episode, "explanation": {}, "facts": {}}],
            "meta": {},
            "insights": {"xai": {f"{merchant}|{day}": {"score": 95}}},
        }
        save_result(store, run_id, 1, [], result)
        assert client.get("/anomalies", params={"source_split": "live"}).json()["total"] == 1
        assert client.get("/reports/dashboard.pdf", params=period).content.startswith(b"%PDF")
        data = client.get("/ops/overview", params=period).json()
        assert data["kpis"]["current"]["transactions"] == 1
        assert data["kpis"]["current"]["merchants_affected"] == 1
        assert data["daily"][0]["expected"] == 4
        assert client.get("/live/status").json()["detection"]["run_id"] == str(run_id)
        save_result(store, new_run(store), 1, [], {"days": [], "episodes": [], "meta": {}})
        xai = client.get(f"/anomalies/{episode_id}/xai")
        assert xai.status_code == 200
        assert xai.json()["days"][0]["xai"]["score"] == 95
        assert "masked_pan" not in xai.text
