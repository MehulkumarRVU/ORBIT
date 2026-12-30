from __future__ import annotations

import json

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.schemas.schemas import (
    ApprovalDecisionRequest,
    ApprovalRequestCreate,
    ApprovalRequestOut,
    DailyPolicyOut,
    DailyPolicyUpdate,
    EmergencyStopRequest,
    EmergencyStopResult,
    ResumeOperationsRequest,
    SecurityStatusOut,
)
from app.security.authority import SecurityAuthority
from app.security.approvals import (
    create_approval_request,
    decide_approval,
    list_approvals,
    list_daily_policies,
    upsert_daily_policy,
)
from app.security.auth import get_auth_mode, require_owner_auth, stable_owner_id
from app.security.emergency_stop import (
    count_pending_approvals,
    ensure_control_state,
    resume_operations,
    trigger_emergency_stop,
)
from app.models.entities import AgentTask

router = APIRouter(prefix="/security")


@router.get("/status", response_model=SecurityStatusOut)
def security_status(db: Session = Depends(get_db)) -> SecurityStatusOut:
    state = ensure_control_state(db)
    policies = [p for p in list_daily_policies(db) if p.enabled]
    return SecurityStatusOut(
        mode=state.mode,
        reason=state.reason,
        triggered_by=state.triggered_by,
        triggered_at=state.triggered_at,
        resumed_at=state.resumed_at,
        auth_mode=get_auth_mode(),
        pending_approvals=count_pending_approvals(db),
        active_policies=len(policies),
    )


@router.post("/emergency-stop", response_model=EmergencyStopResult)
def emergency_stop(
    payload: EmergencyStopRequest,
    db: Session = Depends(get_db),
    actor: str = Depends(require_owner_auth),
) -> EmergencyStopResult:
    state, cancelled_tasks, cancelled_approvals, audit = trigger_emergency_stop(
        db,
        reason=payload.reason,
        triggered_by=actor,
    )
    return EmergencyStopResult(
        mode=state.mode,
        reason=state.reason,
        cancelled_agent_tasks=cancelled_tasks,
        cancelled_background_jobs=int(json.loads(audit.output_json).get("cancelled_background_jobs", 0)),
        cancelled_approvals=cancelled_approvals,
        triggered_at=state.triggered_at,
        audit_log_id=audit.id,
    )


@router.post("/resume", response_model=SecurityStatusOut)
def resume(
    payload: ResumeOperationsRequest,
    db: Session = Depends(get_db),
    actor: str = Depends(require_owner_auth),
) -> SecurityStatusOut:
    if not payload.confirm_resume:
        raise HTTPException(
            status_code=400,
            detail="Explicit confirm_resume=true is required to resume ORBIT operations.",
        )
    resume_operations(db, reason=payload.reason, triggered_by=actor)
    return security_status(db)


@router.get("/approvals", response_model=list[ApprovalRequestOut])
def get_approvals(
    status: str = Query(default=""),
    db: Session = Depends(get_db),
    actor: str = Depends(require_owner_auth),
) -> list[ApprovalRequestOut]:
    return [ApprovalRequestOut.model_validate(r) for r in list_approvals(db, status=status, owner_id=stable_owner_id(actor))]


@router.post("/approvals", response_model=ApprovalRequestOut, status_code=201)
def create_approval(
    payload: ApprovalRequestCreate,
    db: Session = Depends(get_db),
    actor: str = Depends(require_owner_auth),
) -> ApprovalRequestOut:
    if (payload.agent_task_id is None) != (payload.agent_step_id is None):
        raise HTTPException(status_code=422, detail="Agent task and step bindings must be provided together.")
    if payload.agent_task_id is not None and payload.agent_step_id is not None:
        task = db.scalar(select(AgentTask).where(
            AgentTask.id == payload.agent_task_id,
            AgentTask.owner_id == stable_owner_id(actor),
        ))
        if task is None or task.status not in {"planned", "awaiting_approval"}:
            raise HTTPException(status_code=409, detail="Agent task is unavailable for approval binding.")
        try:
            steps = json.loads(task.steps_json or "[]")
        except (TypeError, json.JSONDecodeError) as exc:
            raise HTTPException(status_code=409, detail="Agent task steps are invalid.") from exc
        matches = [
            step for step in steps
            if isinstance(step, dict) and step.get("id") == payload.agent_step_id
        ] if isinstance(steps, list) else []
        if (
            len(matches) != 1
            or matches[0].get("tool") != payload.action_type.strip().lower()
            or payload.resource_summary.strip() != f"tool:{payload.action_type.strip().lower()}"
            or matches[0].get("arguments", {}) != payload.payload
            or not SecurityAuthority(db).requires_approval(payload.action_type)
        ):
            raise HTTPException(status_code=409, detail="Approval does not match the exact agent task step.")

    approval_context = None
    if payload.agent_task_id is not None and payload.agent_step_id is not None:
        approval_context = {
            "owner_id": stable_owner_id(actor),
            "agent_task_id": payload.agent_task_id,
            "agent_step_id": payload.agent_step_id,
        }
    decision = SecurityAuthority(db).authorize_approval_request(
        payload.action_type,
        resource_summary=f"approval:{payload.action_type.strip().lower()}",
        payload={
            "action_type": payload.action_type.strip().lower(),
            "resource_summary": payload.resource_summary.strip(),
            "payload": payload.payload,
            "agent_task_id": payload.agent_task_id,
            "agent_step_id": payload.agent_step_id,
        },
        approval_context=approval_context,
    )
    if not decision.allowed:
        status_code = 409 if decision.approval_status == "stopped" else 403
        raise HTTPException(status_code=status_code, detail=decision.reason)

    try:
        req = create_approval_request(
            db,
            action_type=payload.action_type,
            resource_summary=payload.resource_summary,
            payload=payload.payload,
            requested_by=actor,
            ttl_minutes=payload.ttl_minutes,
            owner_id=stable_owner_id(actor),
            agent_task_id=payload.agent_task_id,
            agent_step_id=payload.agent_step_id,
        )
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    return ApprovalRequestOut.model_validate(req)


@router.post("/approvals/{approval_id}/approve", response_model=ApprovalRequestOut)
def approve_request(
    approval_id: str,
    payload: ApprovalDecisionRequest,
    db: Session = Depends(get_db),
    actor: str = Depends(require_owner_auth),
) -> ApprovalRequestOut:
    decision = SecurityAuthority(db).authorize(
        "approval_decision",
        resource_summary=f"approval:{approval_id}",
        payload={"decision": "approved", "decision_note": payload.decision_note},
        allow_daily_policy=False,
    )
    if not decision.allowed:
        status_code = 409 if decision.approval_status == "stopped" else 403
        raise HTTPException(status_code=status_code, detail=decision.reason)
    req = decide_approval(db, approval_id, approve=True, decision_note=payload.decision_note, owner_id=stable_owner_id(actor))
    if req is None:
        raise HTTPException(status_code=404, detail="Approval request not found")
    return ApprovalRequestOut.model_validate(req)


@router.post("/approvals/{approval_id}/deny", response_model=ApprovalRequestOut)
def deny_request(
    approval_id: str,
    payload: ApprovalDecisionRequest,
    db: Session = Depends(get_db),
    actor: str = Depends(require_owner_auth),
) -> ApprovalRequestOut:
    decision = SecurityAuthority(db).authorize(
        "approval_decision",
        resource_summary=f"approval:{approval_id}",
        payload={"decision": "denied", "decision_note": payload.decision_note},
        allow_daily_policy=False,
    )
    if not decision.allowed:
        status_code = 409 if decision.approval_status == "stopped" else 403
        raise HTTPException(status_code=status_code, detail=decision.reason)
    req = decide_approval(db, approval_id, approve=False, decision_note=payload.decision_note, owner_id=stable_owner_id(actor))
    if req is None:
        raise HTTPException(status_code=404, detail="Approval request not found")
    return ApprovalRequestOut.model_validate(req)


@router.get("/policies", response_model=list[DailyPolicyOut])
def get_policies(
    db: Session = Depends(get_db),
    _actor: str = Depends(require_owner_auth),
) -> list[DailyPolicyOut]:
    return [DailyPolicyOut.model_validate(p) for p in list_daily_policies(db)]


@router.put("/policies/{action_type}", response_model=DailyPolicyOut)
def set_policy(
    action_type: str,
    payload: DailyPolicyUpdate,
    db: Session = Depends(get_db),
    _actor: str = Depends(require_owner_auth),
) -> DailyPolicyOut:
    decision = SecurityAuthority(db).authorize_policy_update(
        action_type,
        resource_summary=f"policy:{action_type.strip().lower()}",
        payload=payload.model_dump(),
    )
    if not decision.allowed:
        status_code = 409 if decision.approval_status == "stopped" else 403
        raise HTTPException(status_code=status_code, detail=decision.reason)
    try:
        policy = upsert_daily_policy(
            db,
            action_type=action_type,
            max_per_day=payload.max_per_day,
            enabled=payload.enabled,
            notes=payload.notes,
        )
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    return DailyPolicyOut.model_validate(policy)
