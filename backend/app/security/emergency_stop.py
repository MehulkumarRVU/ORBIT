from __future__ import annotations

import json
import re
from datetime import datetime, timezone

from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.models.entities import (
    AgentExecution,
    AgentPlanApproval,
    AgentPlanEvent,
    AgentTask,
    AgentDelegation,
    AgentParentResume,
    ApprovalRequest,
    BackgroundJob,
    BackgroundJobEvent,
    SystemControlState,
    ToolExecution,
)
from app.security.zones import sanitize_sensitive_text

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
        try:
            db.commit()
        except IntegrityError:
            # Two first-use requests can race to create the singleton. Keep the
            # winner and continue from the persisted row instead of failing auth.
            db.rollback()
            state = db.get(SystemControlState, GLOBAL_STATE_ID)
            if state is None:
                raise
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
    from app.agents.plan_execution import record_plan_child_outcome, record_plan_root_outcome

    now = _utcnow()
    state = ensure_control_state(db)
    state.mode = "emergency_stopped"
    normalized_reason = reason.strip()[:500]
    state.reason = sanitize_sensitive_text(normalized_reason)
    state.triggered_by = triggered_by.strip()[:120]
    state.triggered_at = now

    # Cancel all queued/planned/awaiting/running agent tasks
    task_res = db.execute(
        update(AgentTask)
        .where(AgentTask.status.in_(
            ["planned", "awaiting_approval", "running", "waiting_children"]
        ))
        .values(
            status="cancelled",
            requires_approval=False,
            result_summary="Cancelled by global Emergency Stop.",
            updated_at=now,
        )
    )
    cancelled_tasks = int(task_res.rowcount or 0)
    pending_plan_approvals = list(db.scalars(
        select(AgentPlanApproval).where(
            AgentPlanApproval.status.in_(("proposed", "approved")),
            AgentPlanApproval.admission_request_id.is_(None),
        )
    ).all())
    for approval in pending_plan_approvals:
        approval.status = "revoked"
        approval.decided_at = now
        db.execute(
            update(AgentTask)
            .where(
                AgentTask.id == approval.root_task_id,
                AgentTask.owner_id == approval.owner_id,
                AgentTask.decomposition_status.in_(("proposed", "approved")),
            )
            .values(decomposition_status="revoked", updated_at=now)
        )
        db.add(AgentPlanEvent(
            approval_id=approval.id,
            owner_id=approval.owner_id,
            root_task_id=approval.root_task_id,
            plan_fingerprint=approval.plan_fingerprint,
            event_type="revoked",
            detail_json='{"reason":"emergency_stop"}',
            created_at=now,
        ))
    db.execute(
        update(AgentExecution)
        .where(AgentExecution.status.in_(["running", "waiting_children", "admitted"]))
        .values(status="cancelled", error_classification="emergency_stop", completed_at=now)
    )

    # Fence queued work and prevent the next step of running work. An external call
    # already dispatched may finish; this state does not claim to undo it.
    queued_jobs = list(
        db.scalars(
            select(BackgroundJob).where(
                BackgroundJob.state.in_(["queued", "retry_wait", "running", "waiting_children"])
            )
        ).all()
    )
    for job in queued_jobs:
        job.state = "cancelled"
        job.updated_at = now
        job.completed_at = now
        job.next_retry_at = None
        job.cancellation_requested_at = job.cancellation_requested_at or now
        job.worker_token = None
        job.lease_expires_at = None
        db.add(
            BackgroundJobEvent(
                job_id=job.id,
                owner_id=job.owner_id,
                event_type="cancelled_by_emergency_stop",
                detail="Job fenced by global Emergency Stop; an already-dispatched action may finish.",
            )
        )

    # M1 delegation admissions are queued but intentionally undispatchable. E-stop
    # still terminalizes their edge so no admitted child appears live after the stop.
    db.execute(
        update(AgentDelegation)
        .where(AgentDelegation.status == "admitted")
        .values(status="cancelled")
    )
    for job in queued_jobs:
        if job.job_type == "agent_task_execution":
            record_plan_root_outcome(
                db,
                job_id=job.id,
                owner_id=job.owner_id,
                status="cancelled",
                classification="emergency_stop",
            )
        elif job.job_type == "delegated_agent_task_execution":
            edge = db.scalar(select(AgentDelegation).where(AgentDelegation.child_job_id == job.id))
            if edge is not None:
                record_plan_child_outcome(
                    db,
                    request_id=edge.request_id,
                    delegation_id=edge.id,
                    task_id=edge.child_task_id,
                    execution_id=edge.child_execution_id,
                    owner_id=job.owner_id,
                    status="cancelled",
                    classification="emergency_stop",
                )
    db.execute(
        update(AgentParentResume)
        .where(AgentParentResume.state.in_(("queued", "running")))
        .values(state="cancelled", error_classification="emergency_stop", updated_at=now, completed_at=now)
    )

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
                "cancelled_background_jobs": len(queued_jobs),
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
    state.reason = sanitize_sensitive_text(normalized_reason)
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
