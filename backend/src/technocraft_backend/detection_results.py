"""Read-only live detection repository; never trains a model or falls back to CSV."""

import json
from datetime import UTC, datetime

from fastapi import HTTPException
from sqlalchemy import text

from . import intraday_results
from .detection_inputs import completed_day
from .ml import config as ml_config
from .schemas import ActivityFilters, filter_values


def first(session, query, **params):
    return session.execute(text(query), params).mappings().first()


def latest(session, version):
    return first(
        session,
        "select * from pipeline.detection_runs where version=:version "
        "and state='completed' order by completed_at desc,id desc limit 1",
        version=version,
    )


def target_day(session, settings):
    if settings.simulation_id:
        row = first(
            session,
            "select target_cutoff from simulation.run where id=:id",
            id=settings.simulation_id,
        )
        return row["target_cutoff"] if row else None
    return completed_day(grace_seconds=settings.detection_grace_seconds)


def live_status(session, settings):
    stamps = first(
        session,
        "select "
        "(select max(id) from public.training_transactions) as received, "
        "(select max(processed_at) from pipeline.transaction_results "
        "where version=:version) as processed, "
        "(select max(published_at) from pipeline.cleaned_transactions "
        "where version=:version and published_at is not null) as published, "
        "(select max(id) from pipeline.profiling_runs where version=:version) as profiling, "
        "(select max(published_at) from pipeline.detection_insights i "
        "join pipeline.detection_runs r "
        "on r.id=i.run_id where r.version=:version "
        "and i.kind in ('forecast_n_tx','forecast_amt_acc','rootcause')) as insights, "
        "(select case when heartbeat_at < now() - interval '30 seconds' then 'stale' "
        "else state end from pipeline.worker_state where consumer_group=:group "
        "and version=:version) as ingestion_worker",
        version=settings.version,
        group=settings.consumer_group,
    )
    detection = status(session, settings, include_reference_updates=False)
    replay = None
    if settings.simulation_id:
        replay = first(
            session,
            "select phase,cursor,completed_through,current_day,config->>'total' as total "
            "from simulation.run where id=:id",
            id=settings.simulation_id,
        )
    return {
        "ingestion": dict(stamps),
        "detection": detection,
        "replay": dict(replay) if replay else None,
        "intraday": intraday_results.snapshot(session, settings, metadata_only=True, replay=replay),
    }


def live_metrics(session, version):
    return dict(
        first(
            session,
            """
        select (select count(*)/60.0 from pipeline.cleaned_transactions
                where version=:version and source_split='live'
                and created_at>=now()-interval '60 seconds') as payments_per_second,
               (select count(*) from pipeline.cleaned_transactions where version=:version
                and source_split='live' and published_at is null) as pending_publications,
               (select percentile_cont(0.95) within group
                       (order by extract(epoch from(published_at-ingested_at))*1000)
                from (select c.published_at,t.ingested_at from pipeline.cleaned_transactions c
                      join public.training_transactions t on t.id=c.transaction_id
                      where c.version=:version and c.source_split='live'
                      and c.published_at>=now()-interval '5 minutes'
                      order by c.published_at desc limit 1000) recent) as publication_p95_ms
        """,
            version=version,
        )
    )


def status(session, settings, *, include_reference_updates=True):
    run = latest(session, settings.version)
    worker = first(
        session,
        "select * from pipeline.worker_state where consumer_group=:group",
        group=f"detection-{settings.version}",
    )
    reference = first(
        session,
        "select cutoff,checksum from pipeline.detection_references where version=:version",
        version=settings.version,
    )
    target = target_day(session, settings)
    pending = run is None or (target is not None and run["cutoff"] < target)
    if run and target and reference and not pending:
        pending = first(
            session,
            "select exists(select 1 from public.training_transactions t "
            "join pipeline.detection_receipts r on r.source_id=t.id and r.version=:version "
            "where t.source_split='live' and t.transaction_day>:train "
            "and t.transaction_day<=:target "
            "and not exists(select 1 from pipeline.detection_coverage c "
            "where c.run_id=:run and c.source_id=t.id)) as pending",
            version=settings.version,
            target=target,
            train=reference["cutoff"],
            run=run["id"],
        )["pending"]
    alive = (
        worker is not None
        and worker["state"] != "stopped"
        and (datetime.now(UTC) - worker["heartbeat_at"]).total_seconds()
        <= max(90, settings.detection_interval_seconds * 2)
    )
    reference_updates = (
        first(
            session,
            "select count(*) as n from public.training_transactions t join "
            "pipeline.detection_references r "
            "on r.version=:version where t.source_split<>'test' and t.id not in "
            "(select unnest(source_ids) from pipeline.detection_references where version=:version) "
            "and (t.source_split='train' or t.transaction_date::date<=r.cutoff)",
            version=settings.version,
        )["n"]
        if include_reference_updates
        else None
    )
    return {
        "mode": settings.detection_results_source,
        "state": (
            "retrying" if worker and worker["error_code"] else "pending" if pending else "current"
        )
        if alive
        else "unavailable",
        "worker_state": worker["state"] if worker else None,
        "heartbeat_at": worker["heartbeat_at"] if worker else None,
        "error_code": worker["error_code"] if worker else None,
        "pending": pending,
        "target_cutoff": target,
        "completed_through": run["cutoff"] if run else None,
        "run_id": str(run["id"]) if run else None,
        "completed_at": run["completed_at"] if run else None,
        "training_cutoff": reference["cutoff"] if reference else None,
        "reference_checksum": reference["checksum"] if reference else None,
        "reference_update_required": int(reference_updates)
        if reference_updates is not None
        else None,
        "unit": "merchant_day",
        "timezone": "Africa/Algiers",
    }


def transaction(session, settings, source_id):
    source = first(
        session,
        "select id,merchant_id,transaction_date::date as day,source_split "
        "from public.training_transactions where id=:id",
        id=source_id,
    )
    if not source:
        raise HTTPException(404, "Transaction not found")
    reference = first(
        session,
        "select cutoff,:id=any(source_ids) as included "
        "from pipeline.detection_references where version=:version",
        version=settings.version,
        id=source_id,
    )
    run = latest(session, settings.version)
    state = "pending"
    target = target_day(session, settings)
    if source["source_split"] == "test":
        state = "evaluation_only"
    elif (
        reference
        and not reference["included"]
        and (
            source["source_split"] == "train"
            or (source["day"] and source["day"] <= reference["cutoff"])
        )
    ):
        state = "reference_update_required"
    elif source["day"] and (target is None or source["day"] > target):
        state = "awaiting_day_close"
    elif run:
        coverage = first(
            session,
            "select state from pipeline.detection_coverage where run_id=:run and source_id=:id",
            run=run["id"],
            id=source_id,
        )
        if coverage:
            state = coverage["state"]
    day = None
    if state == "evaluated" and run:
        row = first(
            session,
            "select payload from pipeline.detection_days where run_id=:run "
            "and merchant_id=:merchant and day=:day",
            run=run["id"],
            merchant=source["merchant_id"],
            day=source["day"],
        )
        if row:
            p = row["payload"]
            day = {
                "score": round(p["anomaly_score"] / 100, 4),
                "is_anomaly": bool(p["is_anomaly"]),
                "episode_id": p.get("episode_id"),
                "signal": p.get("signal"),
            }
    intraday = None
    if source["source_split"] == "live" and state in ("pending", "awaiting_day_close"):
        prediction = intraday_results.snapshot(
            session,
            settings,
            ActivityFilters(
                merchant_id=source["merchant_id"], start_date=source["day"], end_date=source["day"]
            ),
        )
        if prediction["state"] not in ("outside_period", "disabled"):
            intraday = prediction
    return {
        "transaction_id": source_id,
        "state": state,
        "unit": "merchant_day",
        "merchant_id": source["merchant_id"],
        "day": source["day"],
        "run_id": str(run["id"]) if run else None,
        "result": day,
        "intraday": intraday,
    }


def list_anomalies(session, version, filters, anomaly_type=None, level=None, limit=50, offset=0):
    run = latest(session, version)
    if run is None:
        return None
    conditions = ["run_id=:run"]
    params = {"run": run["id"], "limit": limit, "offset": offset}
    for key, value in (
        ("merchant_id", filters.merchant_id),
        ("merchant_category", filters.merchant_category),
        ("anomaly_type", anomaly_type),
        ("criticality", level),
    ):
        if values := filter_values(value):
            conditions.append(f"e.payload->>'{key}'=any(:{key})")
            params[key] = values
    if splits := filter_values(filters.source_split):
        # An episode can start in training and continue into live days.
        params["source_split"] = splits
        day_window = ""
        if filters.start_date:
            day_window += " and d.day>=:start"
        if filters.end_date:
            day_window += " and d.day<=:end"
        conditions.append(
            "(e.payload->>'source_split'=any(:source_split) or exists("
            "select 1 from pipeline.detection_days d where d.run_id=e.run_id "
            "and d.merchant_id=e.merchant_id and d.day between e.start_date and e.end_date "
            "and d.payload->>'episode_id'=e.id "
            "and (case when d.payload->>'split'='test' then 'live' "
            "else d.payload->>'split' end)=any(:source_split)"
            f"{day_window}))"
        )
    if isinstance(filters.payment_channel, str) or isinstance(filters.transaction_status, str):
        # A merchant-day score covers the whole merchant. Scope by matching merchants.
        scope = ["c.version=:version", "c.merchant_id=e.merchant_id"]
        params["version"] = version
        for key in ("payment_channel", "transaction_status"):
            if accepted := filter_values(getattr(filters, key)):
                scope.append(f"c.categories->>'{key}'=any(:{key})")
                params[key] = accepted
        for field, operator, param in (("start_date", ">=", "start"), ("end_date", "<=", "end")):
            if date_value := getattr(filters, field):
                scope.append(f"c.transaction_day{operator}:{param}")
                params[param] = date_value
        if splits := filter_values(filters.source_split):
            scope.append("c.source_split=any(:source_split)")
            params["source_split"] = splits
        conditions.append(
            f"exists(select 1 from pipeline.cleaned_transactions c where {' and '.join(scope)})"
        )
    if filters.start_date:
        conditions.append("end_date>=:start")
        params["start"] = filters.start_date
    if filters.end_date:
        conditions.append("start_date<=:end")
        params["end"] = filters.end_date
    where = " and ".join(conditions)
    total = first(
        session, f"select count(*) as n from pipeline.detection_episodes e where {where}", **params
    )["n"]
    rows = session.execute(
        text(
            f"select payload from pipeline.detection_episodes e where {where} "
            "order by score desc,start_date,id limit :limit offset :offset"
        ),
        params,
    ).mappings()
    return int(total), [r["payload"] for r in rows]


def get_anomaly(session, version, anomaly_id, *, explanation=False):
    column = "e.explanation" if explanation else "e.payload"
    row = first(
        session,
        f"select {column} as payload from pipeline.detection_episodes e "
        "join pipeline.detection_runs r on r.id=e.run_id "
        "where r.version=:version and r.state='completed' and e.id=:id",
        version=version,
        id=anomaly_id,
    )
    if row is None and latest(session, version) is None:
        raise HTTPException(
            503, {"code": "detection_unavailable", "message": "Detection unavailable"}
        )
    return row["payload"] if row else None


def model_card(session, version):
    run = latest(session, version)
    if run is None:
        raise HTTPException(503, "Detection unavailable")
    selection = (
        json.loads(ml_config.MODEL_SELECTION.read_text())
        if ml_config.MODEL_SELECTION.is_file()
        else {}
    )
    anomaly = selection.get("anomaly", {})
    counts = first(
        session,
        "select count(*) as days,count(*) filter (where "
        "(payload->>'is_anomaly')::int=1) as flagged "
        "from pipeline.detection_days where run_id=:run",
        run=run["id"],
    )
    episodes = first(
        session,
        "select count(*) as n from pipeline.detection_episodes where run_id=:run",
        run=run["id"],
    )
    return {
        "selected_model": anomaly.get("selected", "statistical_engine"),
        "selected_by": anomaly.get("selected_by"),
        "consensus_members": anomaly.get("consensus_members", []),
        "held_out_test_metrics": anomaly.get("official_test_oof", {}),
        "forecast_members": [],
        "flagged_days": counts["flagged"],
        "episodes": episodes["n"],
        "submission": None,
    }
