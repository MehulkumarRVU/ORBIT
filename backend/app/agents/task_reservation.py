from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
from uuid import uuid4

from sqlalchemy import exists, or_, select, text, update
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.jobs.service import utcnow
from app.models.entities import (
    AgentDelegation,
    AgentDelegationJobClaim,
    AgentExecution,
    AgentParentResume,
    AgentTask,
    BackgroundJob,
)
from app.tools.execution_fence import ExecutionFenceLost


@dataclass(frozen=True, slots=True)
class AgentTaskReservation:
    task_id: str
    owner_id: str
    token: str
    generation: int
    lease_seconds: int

    def assert_owned(self, db: Session, *, lease_expires_at: datetime | None = None) -> None:
        now = utcnow()
        renewed_until = now + timedelta(seconds=self.lease_seconds)
        if lease_expires_at is not None and lease_expires_at < renewed_until:
            renewed_until = lease_expires_at
        if renewed_until <= now:
            raise ExecutionFenceLost("Agent task reservation cannot outlive current job ownership.")
        try:
            result = db.execute(
                update(AgentTask)
                .where(
                    AgentTask.id == self.task_id,
                    AgentTask.execution_owner_id == self.owner_id,
                    AgentTask.execution_token == self.token,
                    AgentTask.execution_generation == self.generation,
                    AgentTask.status == "running",
                    AgentTask.execution_lease_expires_at > now,
                )
                .values(execution_lease_expires_at=renewed_until)
            )
            db.commit()
        except SQLAlchemyError as exc:
            db.rollback()
            raise ExecutionFenceLost("Agent task reservation could not be verified.") from exc
        if result.rowcount != 1:
            raise ExecutionFenceLost("Agent task reservation is no longer current.")

    def refresh_from_worker(self, session_factory, *, lease_expires_at: datetime | None = None) -> None:
        with session_factory() as db:
            self.assert_owned(db, lease_expires_at=lease_expires_at)


def reserve_agent_task(
    db: Session,
    task_id: str,
    owner_id: str,
    *,
    lease_seconds: int = 120,
    lease_expires_at: datetime | None = None,
) -> AgentTaskReservation | None:
    now = utcnow()
    requested_expiry = now + timedelta(seconds=lease_seconds)
    if lease_expires_at is not None:
        requested_expiry = min(requested_expiry, lease_expires_at)
    if requested_expiry <= now:
        return None
    token = str(uuid4())
    result = db.execute(
        update(AgentTask)
        .where(
            AgentTask.id == task_id,
            AgentTask.owner_id == owner_id,
            # An expired running task has an uncertain side-effect outcome. Do not
            # automatically reclaim it; require a fresh task/review rather than risk replay.
            AgentTask.status.in_(("planned", "awaiting_approval")),
            ~exists().where(
                AgentDelegation.owner_id == owner_id,
                AgentDelegation.child_task_id == AgentTask.id,
            ),
            ~exists().where(
                AgentParentResume.owner_id == owner_id,
                AgentParentResume.parent_task_id == AgentTask.id,
                AgentParentResume.state.in_(("queued", "running")),
            ),
            or_(
                AgentTask.execution_token.is_(None),
                AgentTask.execution_lease_expires_at.is_(None),
                AgentTask.execution_lease_expires_at <= now,
            ),
        )
        .values(
            status="running",
            execution_owner_id=owner_id,
            execution_token=token,
            execution_generation=AgentTask.execution_generation + 1,
            execution_lease_expires_at=requested_expiry,
            updated_at=now,
        )
    )
    if result.rowcount != 1:
        db.rollback()
        return None
    row = db.get(AgentTask, task_id, populate_existing=True)
    if row is None:
        db.rollback()
        return None
    reservation = AgentTaskReservation(
        task_id=task_id,
        owner_id=owner_id,
        token=token,
        generation=row.execution_generation,
        lease_seconds=max(10, min(lease_seconds, 3600)),
    )
    db.commit()
    return reservation


def reserve_parent_resume_task(
    session_factory,
    *,
    resume_id: str,
    task_id: str,
    owner_id: str,
    job_id: str,
    worker_token: str,
    job_generation: int,
    execution_id: str,
    lease_seconds: int,
    lease_expires_at: datetime,
) -> AgentTaskReservation | None:
    """Reserve only the exact parent whose persisted resume intent is worker-owned."""
    now = utcnow()
    requested_expiry = min(now + timedelta(seconds=lease_seconds), lease_expires_at)
    if requested_expiry <= now:
        return None
    token = str(uuid4())
    with session_factory() as db:
        try:
            db.execute(text("BEGIN IMMEDIATE"))
            resume = db.get(AgentParentResume, resume_id)
            job = db.scalar(select(BackgroundJob).where(
                BackgroundJob.id == job_id,
                BackgroundJob.owner_id == owner_id,
                BackgroundJob.job_type == "agent_task_execution",
                BackgroundJob.resource_key == task_id,
                BackgroundJob.state == "running",
                BackgroundJob.worker_token == worker_token,
                BackgroundJob.ownership_generation == job_generation,
                BackgroundJob.lease_expires_at > now,
                BackgroundJob.cancellation_requested_at.is_(None),
            ))
            task = db.scalar(select(AgentTask).where(
                AgentTask.id == task_id,
                AgentTask.owner_id == owner_id,
                AgentTask.last_execution_id == execution_id,
                AgentTask.status.in_(("waiting_children", "planned", "running")),
            ))
            execution = db.scalar(select(AgentExecution).where(
                AgentExecution.id == execution_id,
                AgentExecution.owner_id == owner_id,
                AgentExecution.task_id == task_id,
                AgentExecution.job_id == job_id,
                AgentExecution.status.in_(("waiting_children", "running", "recovery_required")),
            ))
            if (
                resume is None or job is None or task is None or execution is None
                or resume.owner_id != owner_id
                or resume.parent_task_id != task_id
                or resume.parent_job_id != job_id
                or resume.parent_execution_id != execution_id
                or resume.state != "running"
                or resume.worker_generation != job_generation
                or (task.execution_token is not None and task.execution_lease_expires_at is not None
                    and task.execution_lease_expires_at > now)
            ):
                db.rollback()
                return None
            next_generation = task.execution_generation + 1
            changed = db.execute(update(AgentTask).where(
                AgentTask.id == task_id,
                AgentTask.owner_id == owner_id,
                AgentTask.last_execution_id == execution_id,
                AgentTask.status == task.status,
                AgentTask.execution_generation == task.execution_generation,
                (AgentTask.execution_token.is_(None) | (AgentTask.execution_lease_expires_at <= now)),
            ).values(
                status="running",
                execution_owner_id=owner_id,
                execution_token=token,
                execution_generation=next_generation,
                execution_lease_expires_at=requested_expiry,
                updated_at=now,
            ))
            if changed.rowcount != 1:
                db.rollback()
                return None
            db.commit()
            return AgentTaskReservation(
                task_id=task_id,
                owner_id=owner_id,
                token=token,
                generation=next_generation,
                lease_seconds=max(10, min(lease_seconds, 3600)),
            )
        except SQLAlchemyError as exc:
            db.rollback()
            raise ExecutionFenceLost("Parent resume task reservation could not be established.") from exc


def reserve_delegated_child_task(
    session_factory,
    *,
    task_id: str,
    owner_id: str,
    job_id: str,
    worker_token: str,
    job_generation: int,
    claim_token: str,
    claim_generation: int,
    execution_id: str,
    lease_seconds: int,
    lease_expires_at: datetime,
) -> AgentTaskReservation | None:
    """Reserve only the exact admitted child under its live authorized job claim."""
    now = utcnow()
    requested_expiry = min(now + timedelta(seconds=lease_seconds), lease_expires_at)
    if requested_expiry <= now:
        return None
    token = str(uuid4())
    with session_factory() as db:
        try:
            db.execute(text("BEGIN IMMEDIATE"))
            edge = db.scalar(select(AgentDelegation).where(
                AgentDelegation.owner_id == owner_id,
                AgentDelegation.child_task_id == task_id,
                AgentDelegation.child_job_id == job_id,
                AgentDelegation.child_execution_id == execution_id,
                AgentDelegation.status == "admitted",
            ))
            job = db.scalar(select(BackgroundJob).where(
                BackgroundJob.id == job_id,
                BackgroundJob.owner_id == owner_id,
                BackgroundJob.resource_key == task_id,
                BackgroundJob.job_type == "delegated_agent_task_execution",
                BackgroundJob.state == "running",
                BackgroundJob.worker_token == worker_token,
                BackgroundJob.ownership_generation == job_generation,
                BackgroundJob.lease_expires_at > now,
                BackgroundJob.cancellation_requested_at.is_(None),
            ))
            claim = db.get(AgentDelegationJobClaim, job_id)
            execution = db.scalar(select(AgentExecution).where(
                AgentExecution.id == execution_id,
                AgentExecution.owner_id == owner_id,
                AgentExecution.task_id == task_id,
                AgentExecution.job_id == job_id,
                AgentExecution.status == "admitted",
                AgentExecution.ownership_generation == 0,
                AgentExecution.checkpoint_version == 0,
            ))
            if (
                edge is None
                or job is None
                or execution is None
                or claim is None
                or claim.owner_id != owner_id
                or claim.claim_token != claim_token
                or claim.claim_generation != claim_generation
                or claim.authorized_at is None
                or claim.authorized_at > now
                or claim.authorized_claim_token != claim_token
                or claim.authorized_claim_generation != claim_generation
                or claim.lease_expires_at <= now
                or claim.request_id != edge.request_id
                or claim.delegation_id != edge.id
                or claim.task_id != task_id
                or claim.execution_id != execution_id
            ):
                db.rollback()
                return None
            changed = db.execute(update(AgentTask).where(
                AgentTask.id == task_id,
                AgentTask.owner_id == owner_id,
                AgentTask.status == "planned",
                AgentTask.last_execution_id == execution_id,
                AgentTask.execution_token.is_(None),
                AgentTask.execution_generation == 0,
            ).values(
                status="running",
                execution_owner_id=owner_id,
                execution_token=token,
                execution_generation=AgentTask.execution_generation + 1,
                execution_lease_expires_at=requested_expiry,
                updated_at=now,
            ))
            if changed.rowcount != 1:
                db.rollback()
                return None
            row = db.get(AgentTask, task_id, populate_existing=True)
            if row is None:
                db.rollback()
                return None
            db.commit()
            return AgentTaskReservation(
                task_id=task_id,
                owner_id=owner_id,
                token=token,
                generation=row.execution_generation,
                lease_seconds=max(10, min(lease_seconds, 3600)),
            )
        except SQLAlchemyError as exc:
            db.rollback()
            raise ExecutionFenceLost("Delegated child reservation could not be established.") from exc


def release_agent_task(
    db: Session,
    reservation: AgentTaskReservation,
    *,
    preserve_status: bool = False,
) -> bool:
    current = db.get(AgentTask, reservation.task_id, populate_existing=True)
    if (
        current is not None
        and current.execution_owner_id == reservation.owner_id
        and current.execution_token == reservation.token
        and current.execution_generation == reservation.generation
        and current.status == "running"
    ):
        if preserve_status:
            current.status = "planned"
        else:
            current.status = "failed"
            current.result_summary = "Execution ended before a terminal result was committed; inspect side effects before retrying."
    result = db.execute(
        update(AgentTask)
        .where(
            AgentTask.id == reservation.task_id,
            AgentTask.execution_owner_id == reservation.owner_id,
            AgentTask.execution_token == reservation.token,
            AgentTask.execution_generation == reservation.generation,
        )
        .values(
            execution_owner_id=None,
            execution_token=None,
            execution_lease_expires_at=None,
            updated_at=utcnow(),
        )
    )
    db.commit()
    return result.rowcount == 1
