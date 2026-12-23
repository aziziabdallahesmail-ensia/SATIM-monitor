from dataclasses import replace
from datetime import UTC, date, datetime, time, timedelta

import pytest
from fastapi.testclient import TestClient
from test_pipeline import RecordingFeatures, message

from technocraft_backend.api import create_app
from technocraft_backend.config import Settings
from technocraft_backend.intraday import (
    HOLIDAYS,
    LOCAL_TIME,
    assess,
    publish_snapshot,
    reference_dates,
    reference_windows,
    score_merchants,
)
from technocraft_backend.pipeline import Pipeline
from technocraft_backend.schemas import IntradayAssessment


def test_time_matched_volume_and_rejection_rules():
    assert assess(0, 0, [(0, 0)] * 6)["signal"] is None
    assert assess(0, 0, [(14, 0)] * 6)["signal"] == "DROP_VOLUME"
    assert assess(24, 0, [(5, 0)] * 6)["signal"] == "SURGE_VOLUME"
    assert assess(20, 15, [(20, 0)] * 6)["signal"] == "SPIKE_DECLINED"
    assert assess(100, 50, [(10, 0)] * 4)["state"] == "insufficient_history"


def test_reference_days_use_the_same_weekday_and_skip_holidays():
    day = date(2026, 11, 8)
    days = reference_dates(day)
    assert day - timedelta(days=7) not in days  # 1 November is a public holiday.
    assert len(days) == 7
    assert all(d.weekday() == day.weekday() and d < day for d in days)


def test_fallback_reference_windows_match_local_day_types():
    assert reference_windows(date(2026, 11, 1)) == {}
    workdays = reference_windows(date(2026, 12, 23))["recent_day_type"]
    weekends = reference_windows(date(2026, 12, 25))["recent_day_type"]
    assert all(d.weekday() not in (4, 5) for d in workdays)
    assert all(d.weekday() in (4, 5) for d in weekends)
    assert len(weekends) == 8


def test_reference_order_and_new_merchant_coverage():
    day = date(2026, 12, 23)
    windows = reference_windows(day)
    older = windows["extended_same_weekday"][8:]
    new_merchant_days = windows["recent_day_type"][:5]
    rows = [
        {"merchant_id": merchant, "day": reference, "category": "Retail", "n": 12, "declined": 0}
        for merchant, references in (
            ("primary", [day, *windows["recent_same_weekday"], *older]),
            ("extended", [day, *older]),
            ("new", [day, *new_merchant_days]),
            ("dormant", older),
        )
        for reference in references
    ]
    recent = {"primary", "extended", "new"}
    result = {row["merchant_id"]: row for row in score_merchants(rows, day, windows, set(), recent)}
    assert set(result) == recent
    assert result["primary"]["baseline_source"] == "recent_same_weekday"
    assert result["primary"]["reference_days"] == 8
    assert result["extended"]["baseline_source"] == "extended_same_weekday"
    assert result["extended"]["reference_start"] == windows["recent_same_weekday"][-1].isoformat()
    assert result["new"]["baseline_source"] == "recent_day_type"
    assert result["new"]["reference_days"] == 5
    with_exclusion = score_merchants(rows, day, windows, {("new", new_merchant_days[1])}, recent)
    new = next(row for row in with_exclusion if row["merchant_id"] == "new")
    assert new["state"] == "insufficient_history"
    assert new["reference_days"] == 4
    assert new["signal"] is None
    assert "baseline_source" not in new
    legacy_item = {
        key: val
        for key, val in result["primary"].items()
        if key not in ("baseline_source", "reference_start", "reference_end")
    }
    assert IntradayAssessment.model_validate(legacy_item).baseline_source is None


def insert_payment(store, stamp, merchant="MER-999", split="live"):
    with store.connection() as conn:
        source_id = conn.execute(
            "insert into public.training_transactions(merchant_id,masked_pan,transaction_date,"
            "amount,payment_channel,transaction_status,merchant_category,source_split) "
            "values (%s,'synthetic-card',%s,50,'Mobile App','Accepted','Retail',%s) returning id",
            (merchant, stamp, split),
        ).fetchone()["id"]
    return message(
        {
            "id": source_id,
            "merchant_id": merchant,
            "masked_pan": "synthetic-card",
            "transaction_date": stamp.isoformat(),
            "amount": 50,
            "payment_channel": "Mobile App",
            "transaction_status": "Accepted",
            "merchant_category": "Retail",
            "source_split": split,
        },
        offset=source_id,
    )


@pytest.mark.integration
def test_fresh_install_fallback_and_clock_match_across_read_paths(store, artifact):
    day = date(2026, 12, 23)
    through = datetime.combine(day, time(13), LOCAL_TIME)
    settings = Settings(store.pool.conninfo, "intraday-fallback-test-token")
    pipeline = Pipeline(store, artifact, RecordingFeatures())
    older = reference_dates(day, weeks=16)[8:14]
    for previous in older:
        historical = datetime.combine(previous, time(10))
        pipeline.process(
            [
                insert_payment(store, historical + timedelta(minutes=offset), merchant, "train")
                for merchant in ("MER-ACTIVE", "MER-FUTURE")
                for offset in range(12)
            ]
        )
    # This reference date has published activity, but its source ledger is incomplete.
    insert_payment(store, datetime.combine(older[0], time(12)), "MER-GAP", "train")
    cutoff = through.replace(tzinfo=None)
    pipeline.process(
        [
            insert_payment(store, cutoff - timedelta(minutes=1), "MER-ACTIVE"),
            insert_payment(store, cutoff, "MER-ACTIVE"),
            insert_payment(store, cutoff, "MER-FUTURE"),
        ]
    )
    with store.connection() as conn:
        conn.execute("update pipeline.cdc_heartbeat set updated_at=clock_timestamp() where id=1")
    store.heartbeat(settings.consumer_group, settings.version, "running")

    for variant in (
        settings,
        replace(settings, simulation_id="replay", use_incremental_aggregates=False),
    ):
        publish_snapshot(store, variant, through.astimezone(UTC))
        with store.connection() as conn:
            snapshot = conn.execute(
                "select state,evaluated_through,items from pipeline.intraday_snapshots"
            ).fetchone()
        assert snapshot["state"] == "current"
        assert snapshot["evaluated_through"] == through
        (item,) = snapshot["items"]
        assert item["merchant_id"] == "MER-ACTIVE"
        assert item["count"] == 1
        assert item["signal"] == "DROP_VOLUME"
        assert item["baseline_source"] == "extended_same_weekday"
        assert item["reference_days"] == 5
        assert item["reference_end"] == older[1].isoformat()
        if variant is settings:
            expected = snapshot
        else:
            assert snapshot == expected


@pytest.mark.integration
def test_intraday_revision_and_api_keep_confirmed_results_separate(store, artifact):
    day = datetime.now(LOCAL_TIME).date()
    if day.isoformat() in HOLIDAYS:
        pytest.skip("Use an ordinary local day for the live clock integration test")
    through = datetime.combine(day, time(13), LOCAL_TIME)
    settings = Settings(store.pool.conninfo, "intraday-test-token")
    features = RecordingFeatures()
    pipeline = Pipeline(store, artifact, features)
    dates = reference_dates(day)
    for previous in dates:
        historical = datetime.combine(previous, time(10))
        pipeline.process(
            [
                insert_payment(store, historical + timedelta(minutes=offset), split="train")
                for offset in range(12)
            ]
            + [insert_payment(store, datetime.combine(previous, time(18)), "MER-100", "train")]
        )
    with store.connection() as conn:
        conn.execute("update pipeline.cdc_heartbeat set updated_at=clock_timestamp() where id=1")
    store.heartbeat(settings.consumer_group, settings.version, "running")
    publish_snapshot(store, settings, through)
    with TestClient(create_app(settings, store=store, features=features)) as client:
        assert client.get("/detection/intraday").status_code == 401
        client.headers["Authorization"] = f"Bearer {settings.api_token}"
        response = client.get("/detection/intraday")
        assert response.status_code == 200, response.text
        snapshot = response.json()
        assert snapshot["state"] == "current"
        assert client.get("/live/status").json()["intraday"]["id"] == snapshot["id"]
        items = {row["merchant_id"]: row for row in snapshot["items"]}
        assert items["MER-999"]["signal"] == "DROP_VOLUME"
        assert items["MER-100"]["signal"] is None
        assert client.get("/anomalies").json()["availability"] == "not_configured"

        # A backlogged live payment preserves the last successful assessment.
        stamp = datetime.combine(day, time(11))
        payment = insert_payment(store, stamp)
        publish_snapshot(store, settings, through + timedelta(minutes=1))
        late = client.get("/detection/intraday").json()
        assert late["state"] == "ingestion_delayed"
        assert late["evaluated_through"] == snapshot["evaluated_through"]
        assert late["items"] == snapshot["items"]

        # The replayed duplicate maps to the existing canonical payment.
        duplicate = insert_payment(store, stamp)
        later = insert_payment(store, datetime.combine(day, time(16)))
        pipeline.process([payment, duplicate, later])
        publish_snapshot(store, settings, through + timedelta(minutes=2))
        revised = client.get("/detection/intraday", params={"merchant_id": "MER-999"}).json()
        assert revised["id"] != snapshot["id"] and revised["state"] == "current"
        assert len(revised["items"]) == 1
        assert revised["items"][0]["count"] == 1  # duplicate and later hour both excluded
        assert "masked_pan" not in str(revised)
        overview = client.get(
            "/ops/overview/summary",
            params={
                "start_date": day.isoformat(),
                "end_date": day.isoformat(),
                "merchant_id": "MER-999",
            },
        )
        assert overview.status_code == 200, overview.text
        hourly = overview.json()["hourly"]
        assert hourly["evaluated_through"] == revised["evaluated_through"]
        assert sum(row["actual"] for row in hourly["hours"]) == 1
        source_id = payment[2]
        detail = client.get(f"/transactions/{source_id}/detection").json()
        assert detail["result"] is None
        assert detail["intraday"]["items"][0]["count"] == 1
        assert (
            client.get("/detection/intraday", params={"source_split": "train"}).json()["state"]
            == "outside_period"
        )

        with store.connection() as conn:
            conn.execute(
                "update pipeline.intraday_snapshots set published_at=now()-interval '3 min'"
            )
        assert client.get("/detection/intraday").json()["state"] == "stale"
        with store.connection() as conn:
            assert (
                conn.execute("select count(*) as n from pipeline.detection_runs").fetchone()["n"]
                == 0
            )
