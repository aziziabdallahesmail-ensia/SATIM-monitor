"""Administrator accounts and critical-alert email settings (see alerts.py)."""

import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Path
from pydantic import BaseModel, ConfigDict, Field

from . import alerts, response_schemas


class AdminCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=1, max_length=120)
    email: str = Field(min_length=3, max_length=320)
    receives_alerts: bool = True


class AdminUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str | None = Field(default=None, min_length=1, max_length=120)
    email: str | None = Field(default=None, min_length=3, max_length=320)
    receives_alerts: bool | None = None


AdminId = Annotated[uuid.UUID, Path()]


def alerts_router(settings, store, authenticate):
    router = APIRouter(prefix="/alerts", dependencies=[Depends(authenticate)])

    def admin_or_404(conn, admin_id):
        row = conn.execute(
            "select id, name, email, receives_alerts, created_at "
            "from pipeline.admin_accounts where id=%s",
            (admin_id,),
        ).fetchone()
        if row is None:
            raise HTTPException(404, "Administrator not found")
        return row

    @router.get(
        "/status", response_model=response_schemas.AlertStatus, response_model_exclude_unset=True
    )
    def status():
        with store.connection() as conn:
            return {
                "enabled": settings.alerts_enabled,
                "mail_configured": alerts.mail_configured(settings),
                "sender": settings.alert_sender,
                "lookback_days": settings.alert_lookback_days,
                "rule": "critical",
                "admins": alerts.admins(conn),
                "recent": alerts.recent(conn),
            }

    @router.post(
        "/admins",
        response_model=response_schemas.AdminAccount,
        response_model_exclude_unset=True,
        status_code=201,
    )
    def create(body: AdminCreate):
        with store.connection() as conn:
            try:
                return alerts.create_admin(conn, body.name, body.email, body.receives_alerts)
            except ValueError as exc:
                raise HTTPException(422, str(exc)) from None
            except LookupError as exc:
                raise HTTPException(409, str(exc)) from None

    @router.patch(
        "/admins/{admin_id}",
        response_model=response_schemas.AdminAccount,
        response_model_exclude_unset=True,
    )
    def update(admin_id: AdminId, body: AdminUpdate):
        with store.connection() as conn:
            try:
                row = alerts.update_admin(conn, admin_id, body.model_dump())
            except ValueError as exc:
                raise HTTPException(422, str(exc)) from None
            except LookupError as exc:
                raise HTTPException(409, str(exc)) from None
        if row is None:
            raise HTTPException(404, "Administrator not found")
        return row

    @router.delete("/admins/{admin_id}", status_code=204)
    def delete(admin_id: AdminId):
        with store.connection() as conn:
            if not alerts.delete_admin(conn, admin_id):
                raise HTTPException(404, "Administrator not found")

    @router.post(
        "/admins/{admin_id}/test",
        response_model=response_schemas.TestEmailResponse,
        response_model_exclude_unset=True,
    )
    def test(admin_id: AdminId):
        with store.connection() as conn:
            admin = admin_or_404(conn, admin_id)
        subject, text, html = alerts.test_message(settings, admin)
        try:
            alerts.send(settings, [admin["email"]], subject, text, html)
        except alerts.AlertError as exc:
            raise HTTPException(
                503 if not alerts.mail_configured(settings) else 502,
                {"code": "mail_unavailable", "message": str(exc)},
            ) from None
        return {"sent": True, "email": admin["email"]}

    return router
