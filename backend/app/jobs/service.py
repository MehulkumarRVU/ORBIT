from __future__ import annotations

import json
import re
from datetime import datetime, timezone
from typing import Any
from uuid import uuid4
from uuid import UUID

from sqlalchemy import func, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.agents.guards import is_delegated_child_task
from app.agents.plan_approval import PlanApprovalError, append_plan_event, validate_approved_plan_for_admission
from app.agents.registry import get_agent_registry
from app.models.entities import (
    AgentDelegation,
    AgentExecution,
    AgentTask,
    AgentParentResume,
    AgentPlanApproval,
    BackgroundJob,
    BackgroundJobEvent,
)
from app.security.authority import SecurityAuthority
from app.security.emergency_stop import ensure_control_state

JOB_STATES = {"queued", "running", "retry_wait", "waiting_children", "succeeded", "failed", "cancelled"}
TERMINAL_STATES = {"succeeded", "failed", "cancelled"}
TRANSITIONS: dict[str, set[str]] = {
    "queued": {"running", "cancelled"},
    "running": {"retry_wait", "waiting_children", "succeeded", "failed", "cancelled"},
    "retry_wait": {"running", "failed", "cancelled"},
    "waiting_children": {"queued", "cancelled", "failed"},
    "succeeded": set(),
    "failed": set(),
    "cancelled": set(),
}
_IDEMPOTENCY_RE = re.compile(r"^[A-Za-z0-9._:-]{8,120}$")
PENDING_JOB_STATES = ("queued", "running", "retry_wait")


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def count_pending_jobs(db: Session, owner_id: str) -> int:
    """Use the same owner-scoped capacity states for every job admission path."""
    return int(
        db.scalar(
            select(func.count()).select_from(BackgroundJob).where(
                BackgroundJob.owner_id == owner_id,
                BackgroundJob.state.in_(PENDING_JOB_STATES),
            )
        )
        or 0
    )


class JobConflictError(ValueError):
    pass


def _event(db: Session, job: BackgroundJob, event_type: str, detail: str = "") -> None:
    db.add(
        BackgroundJobEvent(
            id=str(uuid4()),
            job_id=job.id,
            owner_id=job.owner_id,
            event_type=event_type,
            detail=detail[:300],
        )
    )


def transition_job(
    db: Session,
    job: BackgroundJob,
    target: str,
    *,
    event_type: str | None = None,
    detail: str = "",
) -> None:
    if target not in JOB_STATES or target not in TRANSITIONS.get(job.state, set()):
        raise JobConflictError(f"Invalid job transition: {job.state} -> {target}.")
    now = utcnow()
    job.state = target
    job.updated_at = now
    if target == "running" and job.started_at is None:
        job.started_at = now
    if target in TERMINAL_STATES:
        job.completed_at = now
    if target != "running":
        job.worker_token = None
        job.lease_expires_at = None
    _event(db, job, event_type or f"state_{target}", detail)


class JobService:
    def __init__(self, db: Session, *, max_attempts: int = 3, max_pending: int = 100) -> None:
        self.db = db
        self.max_attempts = max(1, min(max_attempts, 10))
        self.max_pending = max(1, min(max_pending, 1000))

    def create_agent_execution(
        self,
        *,
        owner_id: str,
        task_id: str,
        approval_ids: list[str],
        idempotency_key: str,
    ) -> BackgroundJob:
        if not _IDEMPOTENCY_RE.fullmatch(idempotency_key):
            raise ValueError("Idempotency-Key must be 8-120 safe ASCII characters.")
        if len(approval_ids) > 6 or any(not isinstance(value, str) or len(value) != 36 for value in approval_ids):
            raise ValueError("Approval identifiers are invalid.")
        try:
            UUID(task_id)
            for approval_id in approval_ids:
                UUID(approval_id)
        except ValueError as exc:
            raise ValueError("Task or approval identifier is invalid.") from exc

        # Resolve the singleton security row before acquiring the admission lock; its
        # first creation commits independently. Then serialize the capacity check/insert.
        ensure_control_state(self.db)
        # Acquire SQLite's write reservation before checking capacity and duplicates.
        # The count and insert then share one serialized transaction.
        if self.db.get_bind().dialect.name == "sqlite":
            if self.db.in_transaction():
                self.db.commit()
            self.db.connection().exec_driver_sql("BEGIN IMMEDIATE")

        task = self.db.scalar(
            select(AgentTask).where(AgentTask.id == task_id, AgentTask.owner_id == owner_id)
        )
        if task is None:
            self.db.rollback()
            raise LookupError("Agent task not found.")
        if is_delegated_child_task(self.db, task, owner_id=owner_id):
            self.db.rollback()
            raise JobConflictError("Admitted delegated child tasks cannot be enqueued through ordinary job execution.")
        validated_input = json.dumps({"task_id": task_id, "approval_ids": approval_ids}, separators=(",", ":"))

        decision = SecurityAuthority(self.db).authorize(
            "agent_runtime",
            resource_summary="agent_job_enqueue",
            payload={"task_id": task_id},
            allow_daily_policy=False,
        )
        if not decision.allowed:
            raise JobConflictError(decision.reason)

        prior = self.db.scalar(
            select(BackgroundJob).where(
                BackgroundJob.owner_id == owner_id,
                BackgroundJob.idempotency_key == idempotency_key,
            )
        )
        if prior is not None:
            if (
                prior.job_type == "agent_task_execution"
                and prior.resource_key == task_id
                and prior.input_json == validated_input
            ):
                self.db.commit()
                return prior
            self.db.rollback()
            raise JobConflictError("Idempotency key was already used for another job.")

        if task.decomposition_status != "not_required":
            if task.decomposition_status != "approved":
                self.db.rollback()
                raise JobConflictError("A decomposition plan must be explicitly approved before execution admission.")
            approval = self.db.scalar(select(AgentPlanApproval).where(
                AgentPlanApproval.owner_id == owner_id,
                AgentPlanApproval.root_task_id == task.id,
            ))
            try:
                if approval is None or approval.admission_request_id is not None:
                    raise PlanApprovalError("Persisted plan approval is unavailable or already admitted.")
                if approval.expires_at <= utcnow():
                    approval.status = "expired"
                    approval.decided_at = utcnow()
                    task.decomposition_status = "expired"
                    task.updated_at = approval.decided_at
                    append_plan_event(self.db, approval, "expired", detail={"reason": "approval_ttl_elapsed"})
                    self.db.commit()
                    raise JobConflictError("Approved decomposition expired; create a new plan before execution.")
                validate_approved_plan_for_admission(
                    self.db,
                    task=task,
                    owner_id=owner_id,
                    approval_id=approval.id,
                    plan_fingerprint=task.decomposition_fingerprint,
                    expected_request_id=None,
                    registry=get_agent_registry(),
                )
            except PlanApprovalError as exc:
                self.db.rollback()
                raise JobConflictError("The approved decomposition is stale, expired, or inconsistent.") from exc

        if task.status not in {"planned", "awaiting_approval"}:
            self.db.rollback()
            raise JobConflictError("Agent task is not in an executable state.")
        pending = count_pending_jobs(self.db, owner_id)
        if pending >= self.max_pending:
            self.db.rollback()
            raise JobConflictError("The background job queue is full.")

        job = BackgroundJob(
            id=str(uuid4()),
            owner_id=owner_id,
            job_type="agent_task_execution",
            resource_key=task_id,
            input_json=validated_input,
            state="queued",
            scheduled_at=utcnow(),
            attempt_count=0,
            max_attempts=self.max_attempts,
            # Agent plans can contain external side effects. An interrupted result is ambiguous.
            retry_safe=False,
            idempotency_key=idempotency_key,
        )
        self.db.add(job)
        _event(self.db, job, "queued", "Agent task execution accepted.")
        try:
            self.db.commit()
        except IntegrityError as exc:
            self.db.rollback()
            existing = self.db.scalar(
                select(BackgroundJob).where(
                    BackgroundJob.owner_id == owner_id,
                    BackgroundJob.idempotency_key == idempotency_key,
                )
            )
            if (
                existing is not None
                and existing.job_type == "agent_task_execution"
                and existing.resource_key == task_id
                and existing.input_json == validated_input
            ):
                return existing
            raise JobConflictError("An active job already exists for this agent task.") from exc
        self.db.refresh(job)
        return job

    def get(self, job_id: str, owner_id: str) -> BackgroundJob | None:
        return self.db.scalar(
            select(BackgroundJob).where(BackgroundJob.id == job_id, BackgroundJob.owner_id == owner_id)
        )

    def list(self, owner_id: str, limit: int = 100) -> list[BackgroundJob]:
        return list(
            self.db.scalars(
                select(BackgroundJob)
                .where(BackgroundJob.owner_id == owner_id)
                .order_by(BackgroundJob.created_at.desc())
                .limit(max(1, min(limit, 100)))
            ).all()
        )

    def cancel(self, job_id: str, owner_id: str) -> BackgroundJob:
        """Persist owner cancellation, terminalizing queued work or flagging running work."""
        from app.agents.plan_execution import record_plan_child_outcome, record_plan_root_outcome

        if self.db.get_bind().dialect.name == "sqlite":
            if self.db.in_transaction():
                self.db.commit()
            self.db.connection().exec_driver_sql("BEGIN IMMEDIATE")

        job = self.get(job_id, owner_id)
        if job is None:
            self.db.rollback()
            raise LookupError("Background job not found.")
        if job.state in TERMINAL_STATES:
            self.db.rollback()
            raise JobConflictError("A terminal job cannot be cancelled again.")

        now = utcnow()
        if job.state in {"queued", "retry_wait", "waiting_children"}:
            job.cancellation_requested_at = now
            transition_job(
                self.db,
                job,
                "cancelled",
                event_type="cancelled_by_owner",
                detail=(
                    "Owner cancelled the waiting parent and admitted children."
                    if job.state == "waiting_children"
                    else "Owner cancelled the job before execution."
                ),
            )
            if job.state == "cancelled" and job.job_type == "agent_task_execution":
                self.db.execute(update(AgentParentResume).where(
                    AgentParentResume.parent_job_id == job.id,
                    AgentParentResume.owner_id == owner_id,
                    AgentParentResume.state.in_(("queued", "running")),
                ).values(
                    state="cancelled",
                    error_classification="owner_cancelled",
                    updated_at=now,
                    completed_at=now,
                ))
                parent_task = self.db.scalar(
                    select(AgentTask).where(
                        AgentTask.id == job.resource_key,
                        AgentTask.owner_id == owner_id,
                        AgentTask.status == "waiting_children",
                    )
                )
                if parent_task is not None and parent_task.last_execution_id:
                    execution = self.db.scalar(
                        select(AgentExecution).where(
                            AgentExecution.id == parent_task.last_execution_id,
                            AgentExecution.owner_id == owner_id,
                            AgentExecution.status == "waiting_children",
                        )
                    )
                    parent_task.status = "cancelled"
                    parent_task.result_summary = "Parent execution and admitted children were cancelled by the owner."
                    parent_task.updated_at = now
                    if execution is not None:
                        execution.status = "cancelled"
                        execution.error_classification = "owner_cancelled"
                        execution.completed_at = now
                    edges = list(self.db.scalars(
                        select(AgentDelegation).where(
                            AgentDelegation.owner_id == owner_id,
                            AgentDelegation.parent_execution_id == parent_task.last_execution_id,
                            AgentDelegation.status == "admitted",
                        )
                    ).all())
                    for edge in edges:
                        child_job = self.db.scalar(select(BackgroundJob).where(
                            BackgroundJob.id == edge.child_job_id,
                            BackgroundJob.owner_id == owner_id,
                            BackgroundJob.state == "queued",
                        ))
                        if child_job is not None:
                            transition_job(
                                self.db, child_job, "cancelled", event_type="cancelled_by_parent",
                                detail="Admitted child was cancelled with its waiting parent.",
                            )
                        child_task = self.db.scalar(select(AgentTask).where(
                            AgentTask.id == edge.child_task_id, AgentTask.owner_id == owner_id,
                        ))
                        if child_task is not None and child_task.status in {"planned", "awaiting_approval"}:
                            child_task.status = "cancelled"
                            child_task.result_summary = "Admitted child was cancelled with its parent."
                            child_task.updated_at = now
                        child_execution = self.db.scalar(select(AgentExecution).where(
                            AgentExecution.id == edge.child_execution_id,
                            AgentExecution.owner_id == owner_id,
                            AgentExecution.status == "admitted",
                        ))
                        if child_execution is not None:
                            child_execution.status = "cancelled"
                            child_execution.error_classification = "parent_cancelled"
                            child_execution.completed_at = now
                        if child_job is not None:
                            record_plan_child_outcome(
                                self.db,
                                request_id=edge.request_id,
                                delegation_id=edge.id,
                                task_id=edge.child_task_id,
                                execution_id=edge.child_execution_id,
                                owner_id=owner_id,
                                status="cancelled",
                                classification="owner_cancelled",
                            )
                        edge.status = "cancelled"
                    record_plan_root_outcome(
                        self.db,
                        job_id=job.id,
                        owner_id=owner_id,
                        status="cancelled",
                        classification="owner_cancelled",
                    )
            elif job.state == "cancelled" and job.job_type == "delegated_agent_task_execution":
                # A queued child cancellation must terminalize its admitted task
                # and execution in the same transaction as the job. This leaves
                # the parent reconciler a coherent cancelled child outcome.
                edge = self.db.scalar(select(AgentDelegation).where(
                    AgentDelegation.owner_id == owner_id,
                    AgentDelegation.child_job_id == job.id,
                    AgentDelegation.status == "admitted",
                ))
                if edge is not None:
                    child_task = self.db.scalar(select(AgentTask).where(
                        AgentTask.id == edge.child_task_id,
                        AgentTask.owner_id == owner_id,
                        AgentTask.last_execution_id == edge.child_execution_id,
                        AgentTask.status.in_(("planned", "awaiting_approval")),
                        AgentTask.execution_token.is_(None),
                    ))
                    child_execution = self.db.scalar(select(AgentExecution).where(
                        AgentExecution.id == edge.child_execution_id,
                        AgentExecution.owner_id == owner_id,
                        AgentExecution.task_id == edge.child_task_id,
                        AgentExecution.job_id == job.id,
                        AgentExecution.status == "admitted",
                        AgentExecution.ownership_generation == 0,
                        AgentExecution.checkpoint_version == 0,
                    ))
                    if child_task is not None and child_execution is not None:
                        child_task.status = "cancelled"
                        child_task.requires_approval = False
                        child_task.result_summary = "Delegated child was cancelled before execution."
                        child_task.updated_at = now
                        child_execution.status = "cancelled"
                        child_execution.error_classification = "owner_cancelled"
                        child_execution.completed_at = now
                        record_plan_child_outcome(
                            self.db,
                            request_id=edge.request_id,
                            delegation_id=edge.id,
                            task_id=edge.child_task_id,
                            execution_id=edge.child_execution_id,
                            owner_id=owner_id,
                            status="cancelled",
                            classification="owner_cancelled",
                        )
        elif job.state == "running":
            if job.cancellation_requested_at is None:
                job.cancellation_requested_at = now
                job.updated_at = now
                _event(self.db, job, "cancellation_requested", "Owner requested cooperative cancellation.")
        else:
            self.db.rollback()
            raise JobConflictError("The job is not in a cancellable state.")

        self.db.commit()
        current = self.db.get(BackgroundJob, job_id, populate_existing=True)
        if current is None:
            raise LookupError("Background job not found.")
        return current


def safe_job_summary(job: BackgroundJob) -> dict[str, Any]:
    return {
        "id": job.id,
        "owner_id": job.owner_id,
        "job_type": job.job_type,
        "state": job.state,
        "created_at": job.created_at,
        "updated_at": job.updated_at,
        "scheduled_at": job.scheduled_at,
        "started_at": job.started_at,
        "completed_at": job.completed_at,
        "attempt_count": job.attempt_count,
        "max_attempts": job.max_attempts,
        "next_retry_at": job.next_retry_at,
        "lease_expires_at": job.lease_expires_at,
        "cancellation_requested_at": job.cancellation_requested_at,
        "error_classification": job.error_classification,
        "error_summary": job.error_summary,
        "idempotency_key": job.idempotency_key,
    }
