from __future__ import annotations

import json
import re
from datetime import datetime, timezone

from sqlalchemy import select, update
from sqlalchemy.orm import Session

from app.models.entities import AgentTask, ApprovalRequest, SystemControlState, ToolExecution
from app.security.zones import detect_red_zone_secret

GLOBAL_STATE_ID = "global"

_EMERGENCY_STOP_RE = re.compile(
    r"^\s*orbit[,\s]+stop\s+all\s+operations[\.\!\s]*$",
    re.IGNORECASE,
)


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def is_emergency_stop_phrase(text: str) -> bool:
    return bool(_EMERGENCY_STOP_RE.match(text or ""))


def ensure_control_state(db: Session) -> SystemControlState:
    state = db.get(SystemControlState, GLOBAL_STATE_ID)
    if state is None:
        state = SystemControlState(id=GLOBAL_STATE_ID, mode="active", reason="", triggered_by="")
        db.add(state)
        db.commit()
    db.refresh(state)
    return state


def is_emergency_stopped(db: Session) -> bool:
    state = ensure_control_state(db)
    return state.mode == "emergency_stopped"


def trigger_emergency_stop(
    db: Session,
    reason: str = "Manual Emergency Stop triggered by owner.",
    triggered_by: str = "owner",
) -> tuple[SystemControlState, int, int, ToolExecution]:
    now = _utcnow()
    state = ensure_control_state(db)
    state.mode = "emergency_stopped"
    normalized_reason = reason.strip()[:500]
    state.reason = (
        "Emergency Stop reason redacted (sensitive credential pattern detected)."
        if detect_red_zone_secret(normalized_reason)
        else normalized_reason
    )
    state.triggered_by = triggered_by.strip()[:120]
    state.triggered_at = now

    # Cancel all queued/planned/awaiting/running agent tasks
    task_res = db.execute(
        update(AgentTask)
        .where(AgentTask.status.in_(["planned", "awaiting_approval", "running"]))
        .values(
            status="cancelled",
            requires_approval=False,
            result_summary="Cancelled by global Emergency Stop.",
            updated_at=now,
        )
    )
    cancelled_tasks = int(task_res.rowcount or 0)

    # Cancel all pending and unconsumed approved requests
    app_res = db.execute(
        update(ApprovalRequest)
        .where(ApprovalRequest.status.in_(["pending", "approved"]))
        .values(
            status="cancelled",
            decision_note="Cancelled by global Emergency Stop.",
            decided_at=now,
        )
    )
    cancelled_approvals = int(app_res.rowcount or 0)

    audit = ToolExecution(
        tool_name="emergency_stop",
        input_json=json.dumps({"reason": state.reason, "triggered_by": state.triggered_by}),
        output_json=json.dumps(
            {
                "mode": "emergency_stopped",
                "cancelled_agent_tasks": cancelled_tasks,
                "cancelled_approvals": cancelled_approvals,
            }
        ),
        approval_status="auto",
        execution_status="success",
    )
    db.add(audit)
    db.commit()
    db.refresh(state)
    db.refresh(audit)
    return state, cancelled_tasks, cancelled_approvals, audit


def resume_operations(db: Session, reason: str, triggered_by: str = "owner") -> tuple[SystemControlState, ToolExecution]:
    now = _utcnow()
    state = ensure_control_state(db)
    state.mode = "active"
    normalized_reason = reason.strip()[:500]
    state.reason = (
        "Resume reason redacted (sensitive credential pattern detected)."
        if detect_red_zone_secret(normalized_reason)
        else normalized_reason
    )
    state.triggered_by = triggered_by.strip()[:120]
    state.resumed_at = now

    db.execute(
        update(ApprovalRequest)
        .where(ApprovalRequest.status.in_(["pending", "approved"]))
        .values(status="cancelled", decision_note="Cancelled during Emergency Stop recovery.", decided_at=now)
    )

    audit = ToolExecution(
        tool_name="emergency_resume",
        input_json=json.dumps({"reason": state.reason, "triggered_by": state.triggered_by}),
        output_json=json.dumps({"mode": "active"}),
        approval_status="approved",
        execution_status="success",
    )
    db.add(audit)
    db.commit()
    db.refresh(state)
    db.refresh(audit)
    return state, audit


def count_pending_approvals(db: Session) -> int:
    rows = db.scalars(select(ApprovalRequest.id).where(ApprovalRequest.status == "pending")).all()
    return len(rows)
