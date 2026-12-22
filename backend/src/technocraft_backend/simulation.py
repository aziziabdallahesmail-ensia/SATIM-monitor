"""Disposable replay control API. Never registered by a normal deployment."""

from datetime import date
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel

from . import response_schemas


class Control(BaseModel):
    action: Literal["start", "pause", "resume", "stop", "end"]


def read_state(conn, run_id):
    row = conn.execute(
        "select *,extract(epoch from(clock_timestamp()-heartbeat_at)) "
        "as heartbeat_age_seconds from simulation.run where id=%s",
        (run_id,),
    ).fetchone()
    if row is None:
        raise HTTPException(503, "Simulation initializing")
    return row


def run_state(store, run_id):
    with store.connection() as conn:
        return read_state(conn, run_id)


def simulation_router(settings, store, authenticate):
    router = APIRouter(prefix="/simulation")
    secured = [Depends(authenticate)]
    run_id = settings.simulation_id

    @router.get(
        "/info", response_model=response_schemas.ReplayInfo, response_model_exclude_unset=True
    )
    def info():
        return {"enabled": True, "run_id": run_id}

    @router.get(
        "/status",
        response_model=response_schemas.ReplayStatus,
        response_model_exclude_unset=True,
        dependencies=secured,
    )
    def status():
        with store.connection() as conn:
            conn.execute("set transaction isolation level repeatable read")
            row = read_state(conn, run_id)
            counts = conn.execute(
                "select count(*)::int as inserted, "
                "count(*) filter(where r.source_id is null)::int as awaiting_cdc, "
                "count(*) filter(where r.state='duplicate')::int as duplicates, "
                "count(*) filter(where r.state='quarantined')::int as quarantined, "
                "count(*) filter(where c.published_at is not null "
                "and r.state<>'duplicate')::int as published, "
                "count(*) filter(where r.state='pending')::int as pending_publication, "
                "percentile_cont(0.95) within group(order by "
                "extract(epoch from(c.published_at-l.committed_at))*1000) "
                "filter(where r.state<>'duplicate' and c.published_at>=l.committed_at) "
                "as publication_p95_ms "
                "from simulation.inserted_rows l left join pipeline.transaction_results r "
                "on r.source_id=l.source_id and r.version=%s "
                "left join pipeline.cleaned_transactions c "
                "on c.transaction_id=r.canonical_id and c.version=r.version where l.run_id=%s",
                (settings.version, run_id),
            ).fetchone()
        return {**row, "counts": counts, "unit": "merchant_day", "timezone": "Africa/Algiers"}

    @router.post(
        "/control",
        response_model=response_schemas.ReplayControl,
        response_model_exclude_unset=True,
        dependencies=secured,
    )
    def control(body: Control):
        allowed = {
            "start": {"ready", "streaming", "draining", "scoring"},
            "pause": {"streaming", "draining", "scoring", "paused"},
            "resume": {"paused", "streaming", "draining", "scoring"},
            "stop": {"ready", "streaming", "draining", "scoring", "paused", "stopped"},
            "end": None,
        }
        with store.connection() as conn:
            row = conn.execute(
                "select phase,requested from simulation.run where id=%s for update", (run_id,)
            ).fetchone()
            if row is None:
                raise HTTPException(503, "Simulation initializing")
            if row["requested"] == "end" or body.action == row["requested"]:
                return {"requested": row["requested"]}
            if allowed[body.action] is not None and row["phase"] not in allowed[body.action]:
                raise HTTPException(409, "Control unavailable in the current phase")
            if row["requested"] == "stop" and body.action != "end":
                raise HTTPException(409, "Stop is already requested")
            conn.execute(
                "update simulation.run set requested=%s where id=%s", (body.action, run_id)
            )
        return {"requested": body.action}

    @router.get(
        "/overview",
        response_model=response_schemas.ReplayOverview,
        response_model_exclude_unset=True,
        dependencies=secured,
    )
    def overview():
        with store.connection() as conn:
            days = conn.execute(
                "select cutoff,state,id,created_at,completed_at,error_code, "
                "extract(epoch from(coalesce(completed_at,clock_timestamp())-created_at)) "
                "as duration_seconds from pipeline.detection_runs "
                "where version=%s order by cutoff,created_at",
                (settings.version,),
            ).fetchall()
            activity = conn.execute(
                "select t.transaction_day as day,count(*)::int as transactions, "
                "count(distinct t.merchant_id)::int as merchants "
                "from simulation.inserted_rows l join public.training_transactions t "
                "on t.id=l.source_id where l.run_id=%s group by 1 order by 1",
                (run_id,),
            ).fetchall()
            merchants = conn.execute(
                "select m.merchant_id,coalesce(a.transactions,0)::int as transactions, "
                "a.latest_transaction_at from (select distinct merchant_id "
                "from public.training_transactions where source_split='train') m "
                "left join (select t.merchant_id,count(*) as transactions, "
                "max(t.transaction_date) as latest_transaction_at "
                "from simulation.inserted_rows l join public.training_transactions t "
                "on t.id=l.source_id where l.run_id=%s group by t.merchant_id) a "
                "on a.merchant_id=m.merchant_id order by m.merchant_id",
                (run_id,),
            ).fetchall()
            metrics = conn.execute(
                "select count(*)::int as transactions, "
                "coalesce(sum(c.amount) filter(where "
                "c.categories->>'transaction_status'='Accepted'),0) "
                "as accepted_value, avg((c.categories->>'transaction_status'='Declined')::int) "
                "as rejection_rate from pipeline.cleaned_transactions c where c.version=%s "
                "and c.published_at is not null and exists("
                "select 1 from simulation.inserted_rows l "
                "where l.run_id=%s and l.source_id=c.transaction_id)",
                (settings.version, run_id),
            ).fetchone()
            model_metrics = conn.execute(
                "select count(*) filter(where cv.state='excluded_model_input')::int as excluded "
                "from simulation.inserted_rows l join simulation.run s on s.id=l.run_id "
                "join pipeline.detection_coverage cv on cv.source_id=l.source_id "
                "and cv.run_id=s.model_run_id where l.run_id=%s",
                (run_id,),
            ).fetchone()
            flags = conn.execute(
                "select count(*)::int as merchant_days, count(distinct d.merchant_id)::int "
                "as affected_merchants from pipeline.detection_days d join simulation.run s "
                "on s.model_run_id=d.run_id where s.id=%s "
                "and d.day>=(s.config->>'first_day')::date "
                "and (d.payload->>'is_anomaly')::int=1",
                (run_id,),
            ).fetchone()
        return {
            "days": days,
            "activity": activity,
            "merchants": merchants,
            "metrics": {**metrics, **model_metrics, **flags},
        }

    @router.get(
        "/transactions",
        response_model=response_schemas.ReplayTransactions,
        response_model_exclude_unset=True,
        dependencies=secured,
    )
    def transactions(
        offset: int = Query(0, ge=0),
        limit: int = Query(50, ge=1, le=200),
        merchant_id: str | None = None,
        start_date: date | None = None,
        end_date: date | None = None,
    ):
        with store.connection() as conn:
            rows = conn.execute(
                "select l.csv_row,l.source_id,l.committed_at,t.merchant_id,t.transaction_date, "
                "t.amount,t.transaction_status,t.payment_channel,r.state,r.reason,r.canonical_id, "
                "c.published_at,cv.state as model_state,s.target_cutoff,d.payload as prediction "
                "from simulation.inserted_rows l join public.training_transactions t "
                "on t.id=l.source_id left join pipeline.transaction_results r "
                "on r.source_id=l.source_id and r.version=%s "
                "left join pipeline.cleaned_transactions c on c.transaction_id=r.canonical_id "
                "and c.version=r.version left join simulation.run s on s.id=l.run_id "
                "left join pipeline.detection_coverage cv on cv.run_id=s.model_run_id "
                "and cv.source_id=l.source_id left join pipeline.detection_days d "
                "on d.run_id=cv.run_id and d.merchant_id=t.merchant_id and d.day=t.transaction_day "
                "where l.run_id=%s and (%s::text is null or t.merchant_id=%s) "
                "and (%s::date is null or t.transaction_day>=%s) "
                "and (%s::date is null or t.transaction_day<=%s) "
                "order by l.csv_row desc limit %s offset %s",
                (
                    settings.version,
                    run_id,
                    merchant_id,
                    merchant_id,
                    start_date,
                    start_date,
                    end_date,
                    end_date,
                    limit,
                    offset,
                ),
            ).fetchall()
        for row in rows:
            prediction = row.pop("prediction")
            target = row.pop("target_cutoff")
            if row["model_state"] is None:
                row["model_state"] = (
                    "awaiting_day_close"
                    if target is None or row["transaction_date"].date() > target
                    else "pending"
                )
            row["prediction"] = (
                {
                    k: prediction.get(k)
                    for k in ("anomaly_score", "is_anomaly", "episode_id", "signal")
                }
                if prediction and row["model_state"] == "evaluated"
                else None
            )
        return {"items": rows}

    @router.get(
        "/merchant-days",
        response_model=response_schemas.ReplayMerchantDays,
        response_model_exclude_unset=True,
        dependencies=secured,
    )
    def merchant_days(merchant_id: str | None = None, model_run_id: str | None = None):
        import uuid

        state = run_state(store, run_id)
        selected = state["model_run_id"]
        if model_run_id:
            try:
                selected = uuid.UUID(model_run_id)
            except ValueError:
                raise HTTPException(422, "Invalid model run ID") from None
        with store.connection() as conn:
            rows = conn.execute(
                "select d.merchant_id,d.day,d.payload from pipeline.detection_days d "
                "join pipeline.detection_runs r on r.id=d.run_id "
                "where d.run_id=%s and r.state='completed' and r.version=%s "
                "and d.day>=(select (config->>'first_day')::date from simulation.run where id=%s) "
                "and (%s::text is null or d.merchant_id=%s) order by d.day,d.merchant_id",
                (selected, settings.version, run_id, merchant_id, merchant_id),
            ).fetchall()
        # Only selected public model aggregates; never return arbitrary feature payloads.
        keys = ("anomaly_score", "is_anomaly", "signal", "episode_id", "n_tx", "health")
        return {
            "run_id": str(selected) if selected else None,
            "items": [
                {
                    "merchant_id": r["merchant_id"],
                    "day": r["day"],
                    **{k: r["payload"].get(k) for k in keys},
                }
                for r in rows
            ],
        }

    return router
