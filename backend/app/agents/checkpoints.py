from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from datetime import datetime
from uuid import uuid4

from sqlalchemy import select, text, update
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session, sessionmaker

from app.jobs.service import utcnow
from app.models.entities import (
    AgentDelegationJobClaim,
    AgentExecution,
    AgentExecutionCheckpoint,
    AgentParentResume,
    AgentTask,
    BackgroundJob,
)
from app.tools.execution_fence import ExecutionFenceLost


@dataclass(frozen=True, slots=True)
class ExecutionCursor:
    execution_id: str
    version: int
    next_step_index: int
    phase: str


def _steps_digest(steps_json: str) -> str:
    return hashlib.sha256(steps_json.encode("utf-8")).hexdigest()


def _begin_immediate(db: Session) -> None:
    # SQLAlchemy autobegins its logical transaction; SQLite has not issued a
    # physical BEGIN yet, so this obtains the writer reservation before reads.
    db.execute(text("BEGIN IMMEDIATE"))


def _assert_live_claim(db: Session, *, task_id: str, owner_id: str, reservation, fence, now: datetime) -> AgentTask:
    job = db.scalar(
        select(BackgroundJob).where(
            BackgroundJob.id == fence.job_id,
            BackgroundJob.owner_id == owner_id,
            BackgroundJob.resource_key == task_id,
            BackgroundJob.state == "running",
            BackgroundJob.worker_token == fence.worker_token,
            BackgroundJob.ownership_generation == fence.generation,
            BackgroundJob.lease_expires_at > now,
            BackgroundJob.cancellation_requested_at.is_(None),
        )
    )
    task = db.scalar(
        select(AgentTask).where(
            AgentTask.id == task_id,
            AgentTask.owner_id == owner_id,
            AgentTask.status == "running",
            AgentTask.execution_owner_id == reservation.owner_id,
            AgentTask.execution_token == reservation.token,
            AgentTask.execution_generation == reservation.generation,
            AgentTask.execution_lease_expires_at > now,
        )
    )
    if (
        job is None
        or task is None
        or task.execution_lease_expires_at is None
        or job.lease_expires_at is None
        or task.execution_lease_expires_at > job.lease_expires_at
    ):
        raise ExecutionFenceLost("Current job and task ownership could not be established for checkpointing.")
    delegated_claim = getattr(fence, "delegated_claim", None)
    if delegated_claim is not None:
        claim_token, claim_generation = delegated_claim
        claim = db.get(AgentDelegationJobClaim, fence.job_id)
        if (
            claim is None
            or claim.owner_id != owner_id
            or claim.claim_token != claim_token
            or claim.claim_generation != claim_generation
            or claim.authorized_at is None
            or claim.authorized_at > now
            or claim.authorized_claim_token != claim_token
            or claim.authorized_claim_generation != claim_generation
            or claim.lease_expires_at <= now
        ):
            raise ExecutionFenceLost("Delegated child claim authorization is no longer current.")
    return task


def start_or_resume_background_execution(
    session_factory: sessionmaker[Session],
    *,
    task_id: str,
    owner_id: str,
    reservation,
    fence,
    agent_id: str,
    registry_version: int,
    definition_fingerprint: str,
    privacy_ceiling: str,
    allow_admitted_execution: bool = False,
) -> ExecutionCursor:
    """Create one logical execution or resume its latest safe checkpoint."""
    now = utcnow()
    with session_factory() as db:
        try:
            _begin_immediate(db)
            task = _assert_live_claim(
                db, task_id=task_id, owner_id=owner_id, reservation=reservation, fence=fence, now=now
            )
            if (
                task.agent_id != agent_id
                or task.registry_version != registry_version
                or task.definition_fingerprint != definition_fingerprint
                or task.privacy_ceiling != privacy_ceiling
            ):
                raise ExecutionFenceLost("Agent definition or privacy identity changed before execution resume.")

            execution = None
            if task.last_execution_id:
                execution = db.scalar(
                    select(AgentExecution).where(
                        AgentExecution.id == task.last_execution_id,
                        AgentExecution.owner_id == owner_id,
                        AgentExecution.task_id == task_id,
                        AgentExecution.job_id == fence.job_id,
                    )
                )
                admitted_child_start = bool(
                    execution is not None
                    and allow_admitted_execution
                    and execution.status == "admitted"
                    and execution.ownership_generation == 0
                    and execution.checkpoint_version == 0
                    and execution.started_at is None
                    and execution.completed_at is None
                )
                if (
                    execution is None
                    or execution.agent_id != agent_id
                    or execution.registry_version != registry_version
                    or execution.definition_fingerprint != definition_fingerprint
                    or execution.privacy_ceiling != privacy_ceiling
                    or (execution.status not in {"recovery_required", "running"} and not admitted_child_start)
                ):
                    raise ExecutionFenceLost("Persisted logical execution identity is missing or incompatible.")
                if execution.status == "running" and execution.ownership_generation == fence.generation:
                    raise ExecutionFenceLost("This job generation already started the logical execution.")
                if admitted_child_start:
                    prior_checkpoint = db.scalar(select(AgentExecutionCheckpoint.id).where(
                        AgentExecutionCheckpoint.execution_id == execution.id,
                    ))
                    if prior_checkpoint is not None:
                        raise ExecutionFenceLost("An admitted child execution unexpectedly has prior checkpoints.")
                    version = 0
                    next_step_index = 0
                else:
                    checkpoint = db.scalar(
                        select(AgentExecutionCheckpoint)
                        .where(
                            AgentExecutionCheckpoint.execution_id == execution.id,
                            AgentExecutionCheckpoint.owner_id == owner_id,
                            AgentExecutionCheckpoint.job_id == fence.job_id,
                            AgentExecutionCheckpoint.task_id == task_id,
                        )
                        .order_by(AgentExecutionCheckpoint.version.desc())
                    )
                    if (
                        checkpoint is None
                        or checkpoint.version != execution.checkpoint_version
                        or checkpoint.phase == "dispatching"
                        or checkpoint.ownership_generation > fence.generation
                        or checkpoint.reservation_generation > reservation.generation
                        or checkpoint.task_steps_sha256 != _steps_digest(task.steps_json or "[]")
                        or checkpoint.next_step_index < 0
                    ):
                        raise ExecutionFenceLost("Latest execution checkpoint is missing, stale, or has uncertain side effects.")
                    version = checkpoint.version
                    next_step_index = checkpoint.next_step_index
                    try:
                        persisted_steps = json.loads(task.steps_json or "[]")
                    except (TypeError, ValueError) as exc:
                        raise ExecutionFenceLost("Persisted task checkpoint payload is malformed.") from exc
                    if not isinstance(persisted_steps, list) or next_step_index > len(persisted_steps):
                        raise ExecutionFenceLost("Persisted task checkpoint cursor is outside the task step list.")
            else:
                if task.status != "running":
                    raise ExecutionFenceLost("AgentTask is not reserved for this execution.")
                execution = AgentExecution(
                    id=str(uuid4()),
                    owner_id=owner_id,
                    agent_id=agent_id,
                    registry_version=registry_version,
                    definition_fingerprint=definition_fingerprint,
                    privacy_ceiling=privacy_ceiling,
                    parent_execution_id=None,
                    root_execution_id=None,
                    delegation_depth=0,
                    task_id=task_id,
                    job_id=fence.job_id,
                    status="running",
                    checkpoint_version=0,
                    ownership_generation=fence.generation,
                    started_at=now,
                )
                db.add(execution)
                execution.root_execution_id = execution.id
                db.flush()
                task.last_execution_id = execution.id
                version = 0
                next_step_index = 0

            execution.status = "running"
            execution.ownership_generation = fence.generation
            execution.started_at = execution.started_at or now
            execution.error_classification = ""
            execution.completed_at = None
            new_version = version + 1
            cursor = AgentExecutionCheckpoint(
                owner_id=owner_id,
                job_id=fence.job_id,
                task_id=task_id,
                execution_id=execution.id,
                version=new_version,
                ownership_generation=fence.generation,
                reservation_generation=reservation.generation,
                phase="ready" if version == 0 else "attempt_started",
                next_step_index=next_step_index,
                task_steps_sha256=_steps_digest(task.steps_json or "[]"),
                created_at=now,
            )
            db.add(cursor)
            execution.checkpoint_version = new_version
            db.commit()
            return ExecutionCursor(execution.id, new_version, next_step_index, cursor.phase)
        except SQLAlchemyError as exc:
            db.rollback()
            fence.mark_lost("checkpoint_database_error")
            raise ExecutionFenceLost("Checkpoint transaction failed; execution dispatch stopped.") from exc
        except Exception:
            db.rollback()
            raise


def append_background_checkpoint(
    session_factory: sessionmaker[Session],
    *,
    task_id: str,
    owner_id: str,
    reservation,
    fence,
    execution_id: str,
    expected_version: int,
    phase: str,
    next_step_index: int,
    active_step_id: int | None,
    steps_json: str,
    task_status: str | None = None,
    requires_approval: bool | None = None,
    result_summary: str | None = None,
    execution_status: str | None = None,
    error_classification: str = "",
    parent_resume_id: str | None = None,
) -> ExecutionCursor:
    """Append one checkpoint under a single current-claim CAS transaction."""
    if phase not in {"ready", "attempt_started", "dispatching", "step_completed", "terminal"}:
        raise ValueError("Unsupported execution checkpoint phase.")
    if next_step_index < 0:
        raise ValueError("Execution checkpoint cursor cannot be negative.")
    now = utcnow()
    with session_factory() as db:
        try:
            _begin_immediate(db)
            task = _assert_live_claim(
                db, task_id=task_id, owner_id=owner_id, reservation=reservation, fence=fence, now=now
            )
            if task.last_execution_id != execution_id:
                raise ExecutionFenceLost("Task no longer points to this logical execution.")

            next_version = expected_version + 1
            changed = db.execute(
                update(AgentExecution)
                .where(
                    AgentExecution.id == execution_id,
                    AgentExecution.owner_id == owner_id,
                    AgentExecution.task_id == task_id,
                    AgentExecution.job_id == fence.job_id,
                    AgentExecution.status == "running",
                    AgentExecution.ownership_generation == fence.generation,
                    AgentExecution.checkpoint_version == expected_version,
                )
                .values(
                    checkpoint_version=next_version,
                    status=execution_status or "running",
                    error_classification=error_classification[:60],
                    completed_at=now if execution_status in {"succeeded", "failed", "cancelled"} else None,
                )
            )
            if changed.rowcount != 1:
                raise ExecutionFenceLost("Execution checkpoint was advanced by another or stale worker.")

            task_values: dict[str, object] = {"steps_json": steps_json, "updated_at": now}
            if task_status is not None:
                task_values["status"] = task_status
            if requires_approval is not None:
                task_values["requires_approval"] = requires_approval
            if result_summary is not None:
                task_values["result_summary"] = result_summary[:1000]
            task_changed = db.execute(
                update(AgentTask)
                .where(
                    AgentTask.id == task_id,
                    AgentTask.owner_id == owner_id,
                    AgentTask.last_execution_id == execution_id,
                    AgentTask.status == "running",
                    AgentTask.execution_owner_id == reservation.owner_id,
                    AgentTask.execution_token == reservation.token,
                    AgentTask.execution_generation == reservation.generation,
                    AgentTask.execution_lease_expires_at > now,
                )
                .values(**task_values)
            )
            if task_changed.rowcount != 1:
                raise ExecutionFenceLost("Task reservation changed before checkpoint commit.")

            db.add(
                AgentExecutionCheckpoint(
                    owner_id=owner_id,
                    job_id=fence.job_id,
                    task_id=task_id,
                    execution_id=execution_id,
                    version=next_version,
                    ownership_generation=fence.generation,
                    reservation_generation=reservation.generation,
                    phase=phase,
                    next_step_index=next_step_index,
                    active_step_id=active_step_id,
                    task_steps_sha256=_steps_digest(steps_json),
                    created_at=now,
                )
            )
            if parent_resume_id is not None and execution_status in {"succeeded", "failed", "cancelled"}:
                resume_state = (
                    "succeeded" if execution_status == "succeeded"
                    else ("cancelled" if execution_status == "cancelled" else "failed")
                )
                resume_changed = db.execute(update(AgentParentResume).where(
                    AgentParentResume.id == parent_resume_id,
                    AgentParentResume.owner_id == owner_id,
                    AgentParentResume.parent_job_id == fence.job_id,
                    AgentParentResume.state == "running",
                    AgentParentResume.worker_generation == fence.generation,
                    AgentParentResume.resume_checkpoint_version.is_not(None),
                ).values(state=resume_state, updated_at=now, completed_at=now,
                         error_classification=error_classification[:60]))
                if resume_changed.rowcount != 1:
                    raise ExecutionFenceLost("Parent resume intent changed before terminal checkpoint commit.")
            db.commit()
            return ExecutionCursor(execution_id, next_version, next_step_index, phase)
        except SQLAlchemyError as exc:
            db.rollback()
            fence.mark_lost("checkpoint_database_error")
            raise ExecutionFenceLost("Checkpoint transaction failed; execution dispatch stopped.") from exc
        except Exception:
            db.rollback()
            raise


def fail_background_execution(
    session_factory: sessionmaker[Session],
    *,
    execution_id: str,
    task_id: str,
    owner_id: str,
    reservation,
    fence,
    classification: str,
    status: str = "failed",
    parent_resume_id: str | None = None,
) -> bool:
    """Record a safe terminal classification only while this generation owns the task."""
    if fence.lost.is_set():
        return False
    now = utcnow()
    with session_factory() as db:
        try:
            _begin_immediate(db)
            live_job = db.scalar(
                select(BackgroundJob.id).where(
                    BackgroundJob.id == fence.job_id,
                    BackgroundJob.owner_id == owner_id,
                    BackgroundJob.resource_key == task_id,
                    BackgroundJob.state == "running",
                    BackgroundJob.worker_token == fence.worker_token,
                    BackgroundJob.ownership_generation == fence.generation,
                    BackgroundJob.lease_expires_at > now,
                )
            )
            live_task = db.scalar(
                select(AgentTask.id).where(
                    AgentTask.id == task_id,
                    AgentTask.owner_id == owner_id,
                    AgentTask.status == "running",
                    AgentTask.execution_owner_id == reservation.owner_id,
                    AgentTask.execution_token == reservation.token,
                    AgentTask.execution_generation == reservation.generation,
                    AgentTask.execution_lease_expires_at > now,
                )
            )
            if live_job is None or live_task is None:
                db.rollback()
                return False
            current = db.execute(
                update(AgentExecution)
                .where(
                    AgentExecution.id == execution_id,
                    AgentExecution.owner_id == owner_id,
                    AgentExecution.task_id == task_id,
                    AgentExecution.job_id == fence.job_id,
                    AgentExecution.status == "running",
                    AgentExecution.ownership_generation == fence.generation,
                )
                .values(status=status, error_classification=classification[:60], completed_at=now)
            )
            if current.rowcount == 1 and parent_resume_id is not None:
                resume_status = "cancelled" if status == "cancelled" else "failed"
                resume_changed = db.execute(update(AgentParentResume).where(
                    AgentParentResume.id == parent_resume_id,
                    AgentParentResume.owner_id == owner_id,
                    AgentParentResume.parent_job_id == fence.job_id,
                    AgentParentResume.state == "running",
                    AgentParentResume.worker_generation == fence.generation,
                ).values(
                    state=resume_status,
                    error_classification=classification[:60],
                    updated_at=now,
                    completed_at=now,
                ))
                if resume_changed.rowcount != 1:
                    raise ExecutionFenceLost("Parent resume intent changed before failure was persisted.")
            db.commit()
            return current.rowcount == 1
        except Exception:
            db.rollback()
            raise


def has_safe_resume_checkpoint(
    session_factory: sessionmaker[Session],
    *,
    execution_id: str,
    task_id: str,
    owner_id: str,
) -> bool:
    with session_factory() as db:
        execution = db.scalar(
            select(AgentExecution).where(
                AgentExecution.id == execution_id,
                AgentExecution.owner_id == owner_id,
                AgentExecution.task_id == task_id,
            )
        )
        task = db.scalar(
            select(AgentTask).where(AgentTask.id == task_id, AgentTask.owner_id == owner_id)
        )
        if execution is None or task is None or task.last_execution_id != execution_id:
            return False
        checkpoint = db.scalar(
            select(AgentExecutionCheckpoint)
            .where(
                AgentExecutionCheckpoint.execution_id == execution_id,
                AgentExecutionCheckpoint.owner_id == owner_id,
                AgentExecutionCheckpoint.job_id == execution.job_id,
                AgentExecutionCheckpoint.task_id == task_id,
            )
            .order_by(AgentExecutionCheckpoint.version.desc())
        )
        return bool(
            execution.status in {"running", "recovery_required"}
            and checkpoint is not None
            and checkpoint.version == execution.checkpoint_version
            and checkpoint.phase in {"ready", "attempt_started", "step_completed"}
            and checkpoint.task_steps_sha256 == _steps_digest(task.steps_json or "[]")
        )
