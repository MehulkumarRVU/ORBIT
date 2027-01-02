from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import random
from collections.abc import Callable
from datetime import datetime, timedelta
from time import monotonic
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import func, or_, select, text, update
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session, sessionmaker

from app.agents.orchestrator import AgentOrchestrator
from app.agents.parent_resumption import (
    ParentResumeAuthorization,
    authorize_claimed_parent_resume,
    reconcile_parent_resumptions,
)
from app.agents.plan_execution import (
    next_approved_plan_child_job,
    reconcile_plan_children,
    record_plan_child_outcome,
    record_plan_root_outcome,
)
from app.agents.registry import AgentRegistry, get_agent_registry
from app.intelligence.router import get_router
from app.jobs.delegated_claims import (
    DelegatedChildClaimError,
    DelegatedChildExecutionAuthorization,
    DelegatedChildWorkerClaim,
    claim_authorized_child_for_worker,
    claim_delegated_child_job,
    authorize_delegated_child_execution,
)
from app.jobs.fencing import JobLeaseFence
from app.jobs.service import _event, utcnow
from app.core.config import get_settings
from app.models.entities import (
    AgentDelegation,
    AgentDelegationJobClaim,
    AgentDelegationRequest,
    AgentExecution,
    AgentExecutionCheckpoint,
    AgentParentResume,
    AgentTask,
    BackgroundJob,
    BackgroundJobEvent,
)
from app.tools.execution_fence import ExecutionCancelled, ExecutionFenceLost, ExecutionTimedOut

logger = logging.getLogger("orbit.jobs")
DELEGATED_CHILD_JOB_TYPE = "delegated_agent_task_execution"


class JobExecutionError(RuntimeError):
    def __init__(self, classification: str, safe_summary: str, *, retryable: bool = False) -> None:
        super().__init__(safe_summary)
        self.classification = classification[:60]
        self.safe_summary = safe_summary[:500]
        self.retryable = retryable


Handler = Callable[[dict[str, Any], sessionmaker[Session], JobLeaseFence], None]


def _execute_agent_task(
    payload: dict[str, Any],
    session_factory: sessionmaker[Session],
    fence: JobLeaseFence,
) -> None:
    task_id = payload.get("task_id")
    approval_ids = payload.get("approval_ids", [])
    if (
        set(payload) != {"task_id", "approval_ids"}
        or not isinstance(task_id, str)
        or not isinstance(approval_ids, list)
        or len(approval_ids) > 6
        or any(not isinstance(value, str) or len(value) != 36 for value in approval_ids)
    ):
        raise JobExecutionError("invalid_payload", "Stored job input failed validation.")
    try:
        UUID(task_id)
        for approval_id in approval_ids:
            UUID(approval_id)
    except ValueError as exc:
        raise JobExecutionError("invalid_payload", "Stored job input failed validation.") from exc

    with session_factory() as db:
        task = db.get(AgentTask, task_id)
        if task is None:
            raise JobExecutionError("task_missing", "The referenced agent task no longer exists.")
        result = AgentOrchestrator(db, get_router()).execute(
            task_id,
            approval_ids=approval_ids,
            owner_id=fence.owner_id,
            execution_fence=fence,
        )
        if result is None:
            raise JobExecutionError("task_missing", "The referenced agent task no longer exists.")
        if result.status == "cancelled":
            raise JobExecutionError("cancelled_or_stopped", "Task execution was blocked or cancelled by current security state.")
        if result.status == "waiting_children":
            return
        if result.status != "completed":
            raise JobExecutionError("agent_task_failed", "One or more agent task steps failed or were denied.")


class JobWorker:
    """Sequential SQLite worker with monotonic generations and per-dispatch fencing."""

    def __init__(
        self,
        session_factory: sessionmaker[Session],
        *,
        poll_seconds: float = 1.0,
        lease_seconds: int = 120,
        retry_base_seconds: float = 2.0,
        retry_max_seconds: float = 60.0,
        max_attempts: int = 3,
        recovery_batch_size: int = 100,
        execution_timeout_seconds: int = 900,
        handlers: dict[str, Handler] | None = None,
        agent_registry: AgentRegistry | None = None,
        jitter: Callable[[float], float] | None = None,
    ) -> None:
        self.session_factory = session_factory
        self.poll_seconds = max(0.1, min(poll_seconds, 30.0))
        self.lease_seconds = max(10, min(lease_seconds, 3600))
        self.retry_base_seconds = max(0.1, retry_base_seconds)
        self.retry_max_seconds = max(self.retry_base_seconds, retry_max_seconds)
        self.max_attempts = max(1, min(max_attempts, 10))
        self.recovery_batch_size = max(1, min(recovery_batch_size, 1000))
        self.execution_timeout_seconds = max(1, min(execution_timeout_seconds, 86400))
        self.recovery_interval_seconds = max(1.0, min(30.0, self.poll_seconds * 10.0))
        self._next_recovery_at = monotonic()
        self._recovery_retry_delay = max(1.0, self.poll_seconds)
        self.handlers = handlers or {"agent_task_execution": _execute_agent_task}
        self.agent_registry = agent_registry or get_agent_registry()
        self.jitter = jitter or (lambda maximum: random.uniform(0.0, maximum))
        self._stop = asyncio.Event()
        self._task: asyncio.Task[None] | None = None
        self.worker_id = str(uuid4())
        self.health_state = "stopped"
        self.consecutive_errors = 0
        self.last_error = ""
        self.last_success_at = None
        self.last_poll_at = None
        self.recovery_pending = False
        self.last_recovery_count = 0
        self.last_recovery_batches = 0
        self.last_reconciled_task_count = 0
        self.recovery_failures = 0
        self.last_recovery_error = ""
        self._active_fence: JobLeaseFence | None = None

    def health_snapshot(self) -> dict[str, Any]:
        return {
            "state": self.health_state,
            "consecutive_errors": self.consecutive_errors,
            "last_error": self.last_error,
            "last_success_at": self.last_success_at,
            "last_poll_at": self.last_poll_at,
            "recovery_pending": self.recovery_pending,
            "last_recovery_count": self.last_recovery_count,
            "last_recovery_batches": self.last_recovery_batches,
            "last_reconciled_task_count": self.last_reconciled_task_count,
            "recovery_failures": self.recovery_failures,
            "last_recovery_error": self.last_recovery_error,
            "execution_timeout_seconds": self.execution_timeout_seconds,
        }

    def _healthy(self) -> None:
        self.health_state = "healthy"
        self.consecutive_errors = 0
        self.last_error = ""
        self.last_success_at = utcnow()

    def _degraded(self, error: Exception | str) -> None:
        self.health_state = "degraded"
        self.consecutive_errors += 1
        self.last_error = error if isinstance(error, str) else type(error).__name__

    async def start(self) -> None:
        if self._task is not None:
            return
        self.health_state = "starting"
        try:
            await asyncio.to_thread(self.recover_expired_leases)
            self._healthy()
        except Exception as exc:
            self._degraded(exc)
            logger.warning("Background worker startup recovery failed (%s); polling will retry.", type(exc).__name__)
        self._stop.clear()
        self._task = asyncio.create_task(self.run(), name="orbit-sqlite-job-worker")

    async def stop(self, timeout: float = 30.0) -> None:
        self.health_state = "stopping"
        self._stop.set()
        task = self._task
        if task is None:
            self.health_state = "stopped"
            return
        try:
            await asyncio.wait_for(asyncio.shield(task), timeout=max(0.1, timeout))
        except TimeoutError:
            logger.warning("Job worker drain exceeds the configured timeout; requesting cooperative cancellation.")
            fence = self._active_fence
            if fence is not None:
                fence.mark_lost("shutdown_requested")
                try:
                    await asyncio.to_thread(self._request_cancel, fence.job_id, fence.owner_id)
                except Exception as exc:
                    fence.mark_lost("shutdown_database_error")
                    self._degraded(exc)
            # Python handlers and already-started OS operations cannot be safely killed.
            await asyncio.shield(task)
        finally:
            self._task = None
            self.health_state = "stopped"

    async def run(self) -> None:
        retry_delay = self.poll_seconds
        while not self._stop.is_set():
            try:
                if monotonic() >= self._next_recovery_at:
                    await asyncio.to_thread(self.recover_expired_leases)
                self.last_poll_at = utcnow()
                processed = await self.process_once()
                if self.health_state != "degraded":
                    self._healthy()
                retry_delay = self.poll_seconds
                if not processed:
                    try:
                        await asyncio.wait_for(self._stop.wait(), timeout=self.poll_seconds)
                    except TimeoutError:
                        pass
            except Exception as exc:
                self._degraded(exc)
                logger.warning("Background worker poll failed (%s); retrying with bounded backoff.", type(exc).__name__)
                try:
                    await asyncio.wait_for(self._stop.wait(), timeout=retry_delay)
                except TimeoutError:
                    pass
                retry_delay = min(30.0, max(self.poll_seconds, retry_delay * 2.0))

    def recover_expired_leases(self, now=None) -> int:
        recovered = 0
        batches = 0
        self.recovery_pending = True
        try:
            while True:
                batch_now = now or utcnow()
                batch_count = 0
                with self.session_factory() as db:
                    db.execute(text("BEGIN IMMEDIATE"))
                    snapshots = list(db.execute(
                        select(
                            BackgroundJob.id, BackgroundJob.owner_id, BackgroundJob.job_type,
                            BackgroundJob.resource_key, BackgroundJob.ownership_generation,
                            BackgroundJob.worker_token, BackgroundJob.lease_expires_at,
                            BackgroundJob.retry_safe, BackgroundJob.attempt_count, BackgroundJob.max_attempts,
                            BackgroundJob.cancellation_requested_at,
                        ).where(
                            BackgroundJob.state == "running",
                            BackgroundJob.lease_expires_at <= batch_now,
                        ).order_by(BackgroundJob.lease_expires_at, BackgroundJob.id)
                        .limit(self.recovery_batch_size)
                    ).all())
                    if not snapshots:
                        db.rollback()
                        break
                    for (job_id, owner_id, job_type, resource_key, generation, worker_token, observed_expiry, retry_safe,
                         attempt_count, max_attempts, cancellation_requested_at) in snapshots:
                        safe_retry = retry_safe and attempt_count < min(max_attempts, self.max_attempts)
                        cancelled = cancellation_requested_at is not None
                        classification = "cancelled_after_lease_expiry" if cancelled else (
                            "lease_expired" if safe_retry else "lease_expired_unknown_outcome"
                        )
                        summary = "Cancellation was requested; any already-started side effect may have an uncertain outcome." if cancelled else (
                            "Expired lease; declared-safe retry scheduled." if safe_retry else
                            "Worker stopped during execution; outcome may be uncertain and was not replayed."
                        )
                        target = "cancelled" if cancelled else ("retry_wait" if safe_retry else "failed")
                        agent_task: AgentTask | None = None
                        agent_execution: AgentExecution | None = None
                        agent_checkpoint: AgentExecutionCheckpoint | None = None
                        if job_type == DELEGATED_CHILD_JOB_TYPE:
                            agent_task = db.scalar(select(AgentTask).where(
                                AgentTask.id == resource_key,
                                AgentTask.owner_id == owner_id,
                            ))
                            if agent_task is not None and agent_task.last_execution_id:
                                agent_execution = db.scalar(select(AgentExecution).where(
                                    AgentExecution.id == agent_task.last_execution_id,
                                    AgentExecution.owner_id == owner_id,
                                    AgentExecution.task_id == resource_key,
                                    AgentExecution.job_id == job_id,
                                ))
                                if agent_execution is not None:
                                    agent_checkpoint = db.scalar(
                                        select(AgentExecutionCheckpoint)
                                        .where(
                                            AgentExecutionCheckpoint.execution_id == agent_execution.id,
                                            AgentExecutionCheckpoint.owner_id == owner_id,
                                            AgentExecutionCheckpoint.job_id == job_id,
                                            AgentExecutionCheckpoint.task_id == resource_key,
                                        )
                                        .order_by(AgentExecutionCheckpoint.version.desc())
                                    )
                            completed_child = bool(
                                agent_task is not None
                                and agent_execution is not None
                                and agent_task.status == "completed"
                                and agent_execution.status == "succeeded"
                                and agent_execution.ownership_generation == generation
                                and agent_execution.checkpoint_version > 0
                                and agent_checkpoint is not None
                                and agent_checkpoint.phase == "terminal"
                                and agent_checkpoint.version == agent_execution.checkpoint_version
                                and agent_checkpoint.owner_id == owner_id
                                and agent_checkpoint.task_id == resource_key
                                and agent_checkpoint.job_id == job_id
                                and agent_checkpoint.execution_id == agent_execution.id
                                and agent_checkpoint.ownership_generation == generation
                                and agent_checkpoint.reservation_generation == agent_task.execution_generation
                                and agent_checkpoint.task_steps_sha256
                                == hashlib.sha256((agent_task.steps_json or "[]").encode("utf-8")).hexdigest()
                                and agent_task.execution_token is None
                                and agent_task.execution_lease_expires_at is None
                            )
                            if completed_child:
                                target = "succeeded"
                                classification = "recovered_completed_delegated_execution"
                                summary = "Delegated child completion was durably checkpointed before worker interruption."
                            else:
                                target = "cancelled" if cancelled else "failed"
                                classification = (
                                    "cancelled_after_lease_expiry" if cancelled else
                                    "delegated_execution_uncertain" if agent_checkpoint is not None
                                    and agent_checkpoint.phase == "dispatching" else
                                    "delegated_execution_interrupted"
                                )
                                summary = (
                                    "Child execution stopped after lease expiry; an already-started side effect may have an uncertain outcome. "
                                    "Automatic replay was disabled."
                                )
                        if job_type == "agent_task_execution":
                            parent_resume = db.scalar(select(AgentParentResume).where(
                                AgentParentResume.parent_job_id == job_id,
                                AgentParentResume.owner_id == owner_id,
                                AgentParentResume.state.in_(("running", "succeeded", "failed", "cancelled")),
                            ))
                            agent_task = db.scalar(
                                select(AgentTask).where(
                                    AgentTask.id == resource_key,
                                    AgentTask.owner_id == owner_id,
                                )
                            )
                            if agent_task is not None and agent_task.last_execution_id:
                                agent_execution = db.scalar(
                                    select(AgentExecution).where(
                                        AgentExecution.id == agent_task.last_execution_id,
                                        AgentExecution.owner_id == owner_id,
                                        AgentExecution.task_id == resource_key,
                                        AgentExecution.job_id == job_id,
                                    )
                                )
                                if agent_execution is not None:
                                    agent_checkpoint = db.scalar(
                                        select(AgentExecutionCheckpoint)
                                        .where(
                                            AgentExecutionCheckpoint.execution_id == agent_execution.id,
                                            AgentExecutionCheckpoint.owner_id == owner_id,
                                            AgentExecutionCheckpoint.job_id == job_id,
                                            AgentExecutionCheckpoint.task_id == resource_key,
                                        )
                                        .order_by(AgentExecutionCheckpoint.version.desc())
                                    )

                            if (
                                agent_task is not None
                                and agent_execution is not None
                                and agent_task.status == "completed"
                                and agent_execution.status == "succeeded"
                                and (
                                    parent_resume is None
                                    or parent_resume.state == "succeeded"
                                )
                            ):
                                target = "succeeded"
                                classification = "recovered_completed_execution"
                                summary = "Agent execution was already durably completed before worker interruption."
                            else:
                                safe_checkpoint = (
                                    agent_execution is not None
                                    and agent_checkpoint is not None
                                    and agent_execution.status in {"running", "recovery_required"}
                                    and agent_execution.agent_id == agent_task.agent_id
                                    and agent_execution.registry_version == agent_task.registry_version
                                    and agent_execution.checkpoint_version == agent_checkpoint.version
                                    and agent_execution.ownership_generation <= generation
                                    and agent_execution.definition_fingerprint
                                    and agent_execution.definition_fingerprint == agent_task.definition_fingerprint
                                    and agent_execution.privacy_ceiling == agent_task.privacy_ceiling
                                    and agent_checkpoint.phase in {"ready", "attempt_started", "step_completed"}
                                    and agent_checkpoint.task_steps_sha256
                                    == hashlib.sha256((agent_task.steps_json or "[]").encode("utf-8")).hexdigest()
                                    and agent_checkpoint.ownership_generation <= generation
                                )
                                no_execution_started = (
                                    agent_task is not None
                                    and agent_task.last_execution_id is None
                                    and agent_task.status in {"planned", "running"}
                                    and agent_task.execution_token is None
                                )
                                expired_task_reservation = (
                                    agent_task is not None
                                    and agent_task.status == "running"
                                    and agent_task.execution_token is not None
                                    and agent_task.execution_lease_expires_at is not None
                                    and agent_task.execution_lease_expires_at <= batch_now
                                )
                                task_available = (
                                    agent_task is not None
                                    and (
                                        agent_task.status in {"planned", "awaiting_approval"}
                                        and agent_task.execution_token is None
                                        or expired_task_reservation
                                    )
                                )
                                resume_before_checkpoint = bool(
                                    parent_resume is not None
                                    and parent_resume.state == "running"
                                    and parent_resume.worker_generation == generation
                                    and parent_resume.resume_checkpoint_version is None
                                    and agent_task is not None
                                    and agent_execution is not None
                                    and agent_execution.status == "waiting_children"
                                    and agent_execution.checkpoint_version == parent_resume.yield_checkpoint_version
                                    and agent_checkpoint is not None
                                    and agent_checkpoint.phase == "waiting_child"
                                    and agent_checkpoint.version == parent_resume.yield_checkpoint_version
                                )
                                resume_after_checkpoint = bool(
                                    parent_resume is not None
                                    and parent_resume.state == "running"
                                    and parent_resume.worker_generation == generation
                                    and parent_resume.resume_checkpoint_version is not None
                                    and safe_checkpoint
                                )
                                if resume_before_checkpoint and agent_task is not None:
                                    task_available = task_available or (
                                        agent_task.status == "waiting_children"
                                        and agent_task.execution_token is None
                                    ) or expired_task_reservation
                                parent_resume_safe = resume_before_checkpoint or resume_after_checkpoint
                                can_resume = (
                                    not cancelled
                                    and task_available
                                    and (parent_resume_safe or no_execution_started or safe_checkpoint)
                                    and attempt_count < min(max_attempts, self.max_attempts)
                                )
                                if cancelled:
                                    target = "cancelled"
                                elif can_resume:
                                    target = "retry_wait"
                                    classification = "checkpoint_resume_scheduled"
                                    summary = "Expired worker claim will resume from the latest verified checkpoint."
                                    safe_retry = True
                                else:
                                    target = "failed"
                                    classification = (
                                        "lease_expired_uncertain_checkpoint"
                                        if agent_checkpoint is not None and agent_checkpoint.phase == "dispatching"
                                        else "lease_expired_unknown_outcome"
                                    )
                                    summary = "Execution continuity could not be proven safe; no automatic replay was allowed."
                        if job_type == DELEGATED_CHILD_JOB_TYPE:
                            safe_retry = False
                        delay = self._retry_delay(attempt_count) if safe_retry and not cancelled else None
                        result = db.execute(
                            update(BackgroundJob)
                            .where(
                                BackgroundJob.id == job_id,
                                BackgroundJob.state == "running",
                                BackgroundJob.worker_token == worker_token,
                                BackgroundJob.ownership_generation == generation,
                                BackgroundJob.lease_expires_at == observed_expiry,
                                BackgroundJob.lease_expires_at <= batch_now,
                            (BackgroundJob.cancellation_requested_at.is_not(None)
                             if cancellation_requested_at is not None
                             else BackgroundJob.cancellation_requested_at.is_(None)),
                            )
                            .values(
                                state=target, updated_at=batch_now,
                                completed_at=None if target == "retry_wait" else batch_now,
                                worker_token=None, lease_expires_at=None,
                                next_retry_at=batch_now + timedelta(seconds=delay) if delay is not None else None,
                                error_classification=classification, error_summary=summary,
                            )
                        )
                        if result.rowcount != 1:
                            continue
                        if job_type == "agent_task_execution":
                            if (
                                agent_task is not None
                                and agent_task.execution_token is not None
                                and agent_task.execution_lease_expires_at is not None
                                and agent_task.execution_lease_expires_at <= batch_now
                            ):
                                task_target = "planned" if target == "retry_wait" else ("completed" if target == "succeeded" else target)
                                task_changed = db.execute(
                                    update(AgentTask)
                                    .where(
                                        AgentTask.id == resource_key,
                                        AgentTask.owner_id == owner_id,
                                        AgentTask.execution_owner_id == agent_task.execution_owner_id,
                                        AgentTask.execution_token == agent_task.execution_token,
                                        AgentTask.execution_generation == agent_task.execution_generation,
                                        AgentTask.execution_lease_expires_at == agent_task.execution_lease_expires_at,
                                    )
                                    .values(
                                        status=task_target,
                                        requires_approval=False if target in {"failed", "cancelled"} else agent_task.requires_approval,
                                        execution_owner_id=None,
                                        execution_token=None,
                                        execution_lease_expires_at=None,
                                        updated_at=batch_now,
                                        result_summary=(summary if target != "retry_wait" else agent_task.result_summary),
                                    )
                                )
                                if task_changed.rowcount != 1:
                                    db.rollback()
                                    raise SQLAlchemyError("AgentTask recovery CAS failed after job recovery CAS.")
                            elif (
                                agent_task is not None
                                and agent_task.execution_token is None
                                and target in {"failed", "cancelled"}
                                and agent_task.status in {"planned", "awaiting_approval"}
                            ):
                                db.execute(
                                    update(AgentTask)
                                    .where(
                                        AgentTask.id == resource_key,
                                        AgentTask.owner_id == owner_id,
                                        AgentTask.status == agent_task.status,
                                        AgentTask.execution_token.is_(None),
                                    )
                                    .values(
                                        status=target,
                                        requires_approval=False,
                                        updated_at=batch_now,
                                        result_summary=summary,
                                    )
                                )
                            if agent_execution is not None and target == "retry_wait":
                                db.execute(
                                    update(AgentExecution)
                                    .where(
                                        AgentExecution.id == agent_execution.id,
                                        AgentExecution.owner_id == owner_id,
                                        AgentExecution.checkpoint_version == agent_execution.checkpoint_version,
                                        AgentExecution.status.in_(("running", "recovery_required")),
                                    )
                                    .values(status="recovery_required", completed_at=None, error_classification=classification)
                                )
                            elif agent_execution is not None and target in {"failed", "cancelled"}:
                                db.execute(
                                    update(AgentExecution)
                                    .where(
                                        AgentExecution.id == agent_execution.id,
                                        AgentExecution.owner_id == owner_id,
                                        AgentExecution.status.in_(("running", "recovery_required")),
                                    )
                                    .values(status=target, error_classification=classification, completed_at=batch_now)
                                )
                            if parent_resume is not None and parent_resume.state == "running":
                                if target == "retry_wait":
                                    resume_changed = db.execute(update(AgentParentResume).where(
                                        AgentParentResume.id == parent_resume.id,
                                        AgentParentResume.state == "running",
                                        AgentParentResume.worker_generation == generation,
                                    ).values(
                                        state="queued",
                                        worker_generation=0,
                                        updated_at=batch_now,
                                        error_classification=classification,
                                    ))
                                    if resume_changed.rowcount != 1:
                                        db.rollback()
                                        raise SQLAlchemyError("Parent resume recovery CAS failed while requeueing safe work.")
                                elif target in {"failed", "cancelled"}:
                                    self._finalize_parent_resume_recovery(
                                        db,
                                        parent_resume,
                                        owner_id=owner_id,
                                        job_id=job_id,
                                        generation=generation,
                                        task=agent_task,
                                        execution=agent_execution,
                                        status=target,
                                        classification=classification,
                                        now=batch_now,
                                    )
                        elif job_type == DELEGATED_CHILD_JOB_TYPE:
                            if agent_task is not None and target in {"failed", "cancelled"}:
                                if (
                                    agent_task.execution_token is None
                                    and agent_task.status in {"planned", "awaiting_approval"}
                                ):
                                    db.execute(update(AgentTask).where(
                                        AgentTask.id == resource_key,
                                        AgentTask.owner_id == owner_id,
                                        AgentTask.last_execution_id == (agent_execution.id if agent_execution else None),
                                        AgentTask.status == agent_task.status,
                                        AgentTask.execution_token.is_(None),
                                    ).values(
                                        status=target,
                                        requires_approval=False,
                                        result_summary=summary,
                                        updated_at=batch_now,
                                    ))
                                elif (
                                    agent_task.status == "running"
                                    and agent_task.execution_token is not None
                                    and agent_task.execution_lease_expires_at is not None
                                    and agent_task.execution_lease_expires_at <= batch_now
                                ):
                                    task_changed = db.execute(update(AgentTask).where(
                                        AgentTask.id == resource_key,
                                        AgentTask.owner_id == owner_id,
                                        AgentTask.last_execution_id == (agent_execution.id if agent_execution else None),
                                        AgentTask.status == "running",
                                        AgentTask.execution_owner_id == agent_task.execution_owner_id,
                                        AgentTask.execution_token == agent_task.execution_token,
                                        AgentTask.execution_generation == agent_task.execution_generation,
                                        AgentTask.execution_lease_expires_at == agent_task.execution_lease_expires_at,
                                        AgentTask.execution_lease_expires_at <= batch_now,
                                    ).values(
                                        status=target,
                                        requires_approval=False,
                                        execution_owner_id=None,
                                        execution_token=None,
                                        execution_lease_expires_at=None,
                                        result_summary=summary,
                                        updated_at=batch_now,
                                    ))
                                    if task_changed.rowcount != 1:
                                        db.rollback()
                                        raise SQLAlchemyError("Delegated task recovery CAS failed.")
                            if agent_execution is not None and target in {"failed", "cancelled"}:
                                db.execute(update(AgentExecution).where(
                                    AgentExecution.id == agent_execution.id,
                                    AgentExecution.owner_id == owner_id,
                                    AgentExecution.task_id == resource_key,
                                    AgentExecution.job_id == job_id,
                                    AgentExecution.ownership_generation == agent_execution.ownership_generation,
                                    AgentExecution.status.in_(("admitted", "running", "recovery_required")),
                                ).values(
                                    status=target,
                                    error_classification=classification,
                                    completed_at=batch_now,
                                ))
                        db.add(BackgroundJobEvent(
                            job_id=job_id, owner_id=owner_id,
                            event_type=(
                                "cancelled" if target == "cancelled" else
                                "recovered_completed" if target == "succeeded" else
                                "lease_expired_retry" if target == "retry_wait" else
                                "lease_expired_unknown_outcome"
                            ),
                            detail=classification,
                        ))
                        batch_count += 1
                    db.commit()
                recovered += batch_count
                batches += 1
                self.last_recovery_count = recovered
                self.last_recovery_batches = batches
            self.last_recovery_count = recovered
            self.last_recovery_batches = batches
            self.last_reconciled_task_count = self._reconcile_expired_task_reservations(now)
            self.recovery_pending = False
            self.last_recovery_error = ""
            self._recovery_retry_delay = max(1.0, self.poll_seconds)
            self._next_recovery_at = monotonic() + self.recovery_interval_seconds
            return recovered
        except Exception as exc:
            self.recovery_pending = True
            self.recovery_failures += 1
            self.last_recovery_error = type(exc).__name__
            self._recovery_retry_delay = min(30.0, max(self.poll_seconds, self._recovery_retry_delay * 2.0))
            self._next_recovery_at = monotonic() + self._recovery_retry_delay
            self._degraded(exc)
            raise

    def _reconcile_expired_task_reservations(self, now=None) -> int:
        """Mark expired running reservations failed without making them executable again."""
        reconciled = 0
        while True:
            batch_now = now or utcnow()
            batch_count = 0
            with self.session_factory() as db:
                snapshots = list(db.execute(
                    select(
                        AgentTask.id,
                        AgentTask.execution_owner_id,
                        AgentTask.execution_token,
                        AgentTask.execution_generation,
                        AgentTask.execution_lease_expires_at,
                        AgentTask.last_execution_id,
                    ).where(
                        AgentTask.status == "running",
                        AgentTask.execution_token.is_not(None),
                        AgentTask.execution_lease_expires_at <= batch_now,
                    ).order_by(AgentTask.execution_lease_expires_at, AgentTask.id)
                    .limit(self.recovery_batch_size)
                ).all())
                if not snapshots:
                    db.rollback()
                    return reconciled
                for task_id, owner_id, token, generation, lease_expires_at, execution_id in snapshots:
                    changed = db.execute(
                        update(AgentTask)
                        .where(
                            AgentTask.id == task_id,
                            AgentTask.status == "running",
                            AgentTask.execution_owner_id == owner_id,
                            AgentTask.execution_token == token,
                            AgentTask.execution_generation == generation,
                            AgentTask.execution_lease_expires_at == lease_expires_at,
                            AgentTask.execution_lease_expires_at <= batch_now,
                        )
                        .values(
                            status="failed",
                            requires_approval=False,
                            result_summary=(
                                "Agent task reservation expired. The operation outcome may be uncertain; "
                                "review side effects and create a fresh task before retrying."
                            ),
                            execution_owner_id=None,
                            execution_token=None,
                            execution_lease_expires_at=None,
                            updated_at=batch_now,
                        )
                    )
                    if changed.rowcount == 1:
                        batch_count += 1
                        if execution_id is not None:
                            db.execute(
                                update(AgentExecution)
                                .where(
                                    AgentExecution.id == execution_id,
                                    AgentExecution.owner_id == owner_id,
                                    AgentExecution.task_id == task_id,
                                    AgentExecution.status == "running",
                                )
                                .values(
                                    status="failed",
                                    error_classification="agent_task_lease_expired",
                                    completed_at=batch_now,
                                )
                            )
                db.commit()
            reconciled += batch_count
            if batch_count == 0:
                return reconciled

    async def process_once(self) -> bool:
        await asyncio.to_thread(
            reconcile_plan_children,
            self.session_factory,
            registry=self.agent_registry,
        )
        await asyncio.to_thread(
            reconcile_parent_resumptions,
            self.session_factory,
            registry=self.agent_registry,
            max_pending=get_settings().job_max_pending,
            execution_timeout_seconds=self.execution_timeout_seconds,
        )
        claimed = await asyncio.to_thread(self._claim_one)
        delegated_claim: DelegatedChildWorkerClaim | None = None
        if claimed is None:
            delegated_claim = await asyncio.to_thread(self._claim_authorized_child_one)
            if delegated_claim is not None:
                claimed = (
                    delegated_claim.job_id,
                    delegated_claim.worker_token,
                    delegated_claim.job_generation,
                    delegated_claim.owner_id,
                )
        if claimed is None:
            self._healthy()
            return False
        job_id, token, generation, owner_id = claimed
        fence = JobLeaseFence(
            self.session_factory,
            job_id=job_id,
            owner_id=owner_id,
            worker_token=token,
            generation=generation,
            lease_seconds=self.lease_seconds,
            timeout_seconds=self.execution_timeout_seconds,
            delegated_claim=(
                (delegated_claim.claim_token, delegated_claim.claim_generation)
                if delegated_claim is not None else None
            ),
            delegated_identity=(
                (
                    delegated_claim.request_id,
                    delegated_claim.delegation_id,
                    delegated_claim.task_id,
                    delegated_claim.execution_id,
                )
                if delegated_claim is not None else None
            ),
            delegated_authorization=(delegated_claim.authorization if delegated_claim is not None else None),
        )
        self._active_fence = fence
        heartbeat = asyncio.create_task(self._heartbeat(fence))
        try:
            await asyncio.to_thread(self._execute_claimed, job_id, token, generation, owner_id, fence)
        except Exception as exc:
            fence.mark_lost("handler_or_database_error")
            self.recovery_pending = True
            scheduled_recovery = monotonic() + self.recovery_interval_seconds
            if self._next_recovery_at > scheduled_recovery:
                self._next_recovery_at = scheduled_recovery
            self._degraded(exc)
            raise
        finally:
            self._active_fence = None
            heartbeat.cancel()
            try:
                await heartbeat
            except asyncio.CancelledError:
                pass
        if fence.loss_reason == "parent_yielded":
            self._healthy()
        elif fence.lost.is_set():
            self._degraded(fence.loss_reason or "lease_lost")
        else:
            self._healthy()
        return True

    def _claim_authorized_child_one(self) -> DelegatedChildWorkerClaim | None:
        claim = self._claim_ready_authorized_child()
        if claim is not None:
            return claim
        with self.session_factory() as db:
            candidate = next_approved_plan_child_job(db)
        if candidate is None:
            return None
        job_id, owner_id = candidate
        try:
            child_claim = claim_delegated_child_job(
                self.session_factory,
                job_id=job_id,
                owner_id=owner_id,
                registry=self.agent_registry,
                lease_seconds=self.lease_seconds,
            )
        except DelegatedChildClaimError:
            with self.session_factory() as db:
                persisted = db.get(AgentDelegationJobClaim, job_id)
                job = db.get(BackgroundJob, job_id)
                if (
                    persisted is not None
                    and persisted.owner_id == owner_id
                    and persisted.lease_expires_at > utcnow()
                    and job is not None
                    and job.owner_id == owner_id
                    and job.state == "queued"
                ):
                    return None
            raise
        authorize_delegated_child_execution(
            self.session_factory,
            job_id=job_id,
            owner_id=owner_id,
            claim_token=child_claim.token,
            claim_generation=child_claim.generation,
            registry=self.agent_registry,
        )
        return self._claim_ready_authorized_child()

    def _claim_ready_authorized_child(self) -> DelegatedChildWorkerClaim | None:
        token = f"{self.worker_id}:{uuid4()}"
        return claim_authorized_child_for_worker(
            self.session_factory,
            registry=self.agent_registry,
            worker_token=token,
            lease_seconds=self.lease_seconds,
        )

    def _record_plan_child_outcome(
        self,
        db: Session,
        fence: JobLeaseFence,
        status: str,
        classification: str,
    ) -> None:
        identity = fence.delegated_identity
        if identity is None:
            return
        request_id, delegation_id, task_id, execution_id = identity
        record_plan_child_outcome(
            db,
            request_id=request_id,
            delegation_id=delegation_id,
            task_id=task_id,
            execution_id=execution_id,
            owner_id=fence.owner_id,
            status=status,
            classification=classification,
        )

    def _claim_one(self) -> tuple[str, str, int, str] | None:
        now = utcnow()
        token = f"{self.worker_id}:{uuid4()}"
        with self.session_factory() as db:
            db.execute(text("BEGIN IMMEDIATE"))
            candidate = (
                select(BackgroundJob.id)
                .where(
                    BackgroundJob.state.in_(("queued", "retry_wait")),
                    # P2.2.4.6 admits child rows for provenance/capacity only. A
                    # future separately authorized milestone must explicitly add
                    # this handler before these jobs can ever be claimed.
                    BackgroundJob.job_type != DELEGATED_CHILD_JOB_TYPE,
                    BackgroundJob.cancellation_requested_at.is_(None),
                    or_(BackgroundJob.scheduled_at.is_(None), BackgroundJob.scheduled_at <= now),
                    or_(BackgroundJob.next_retry_at.is_(None), BackgroundJob.next_retry_at <= now),
                )
                .order_by(BackgroundJob.created_at)
                .limit(1)
                .scalar_subquery()
            )
            changed = db.execute(
                update(BackgroundJob)
                .where(
                    BackgroundJob.id == candidate,
                    BackgroundJob.state.in_(("queued", "retry_wait")),
                    BackgroundJob.job_type != DELEGATED_CHILD_JOB_TYPE,
                    BackgroundJob.cancellation_requested_at.is_(None),
                    or_(BackgroundJob.scheduled_at.is_(None), BackgroundJob.scheduled_at <= now),
                    or_(BackgroundJob.next_retry_at.is_(None), BackgroundJob.next_retry_at <= now),
                )
                .values(
                    state="running",
                    worker_token=token,
                    ownership_generation=BackgroundJob.ownership_generation + 1,
                    lease_expires_at=now + timedelta(seconds=self.lease_seconds),
                    started_at=func.coalesce(BackgroundJob.started_at, now),
                    attempt_count=BackgroundJob.attempt_count + 1,
                    updated_at=now,
                    next_retry_at=None,
                )
            )
            if changed.rowcount != 1:
                db.rollback()
                return None
            job = db.scalar(select(BackgroundJob).where(BackgroundJob.worker_token == token))
            if job is None:
                db.rollback()
                return None
            resume = db.scalar(select(AgentParentResume).where(
                AgentParentResume.parent_job_id == job.id,
                AgentParentResume.owner_id == job.owner_id,
                AgentParentResume.state == "queued",
            ))
            if resume is not None:
                resume_changed = db.execute(update(AgentParentResume).where(
                    AgentParentResume.id == resume.id,
                    AgentParentResume.owner_id == job.owner_id,
                    AgentParentResume.state == "queued",
                    AgentParentResume.worker_generation == 0,
                ).values(
                    state="running",
                    worker_generation=job.ownership_generation,
                    updated_at=now,
                ))
                if resume_changed.rowcount != 1:
                    db.rollback()
                    return None
                _event(db, job, "parent_resume_claimed", f"Claimed resume intent at generation {job.ownership_generation}.")
            _event(db, job, "claimed", f"Claimed generation {job.ownership_generation}.")
            result = (job.id, token, job.ownership_generation, job.owner_id)
            db.commit()
            return result

    async def _heartbeat(self, fence: JobLeaseFence) -> None:
        interval = max(0.1, min(self.lease_seconds / 3.0, self.execution_timeout_seconds / 3.0))
        while True:
            await asyncio.sleep(interval)
            try:
                owned = await asyncio.to_thread(fence.heartbeat)
            except Exception as exc:
                fence.mark_lost("heartbeat_error")
                self._degraded(exc)
                logger.warning("Background job heartbeat failed (%s); handler dispatch is fenced.", type(exc).__name__)
                return
            if not owned:
                self._degraded(fence.loss_reason or "heartbeat_lost")
                return

    def _execute_claimed(
        self,
        job_id: str,
        token: str,
        generation: int,
        owner_id: str,
        fence: JobLeaseFence,
    ) -> None:
        # Copy the small validated payload and close this read transaction before handler work.
        with self.session_factory() as db:
            job = db.scalar(
                select(BackgroundJob).where(
                    BackgroundJob.id == job_id,
                    BackgroundJob.owner_id == owner_id,
                    BackgroundJob.state == "running",
                    BackgroundJob.worker_token == token,
                    BackgroundJob.ownership_generation == generation,
                    BackgroundJob.lease_expires_at > utcnow(),
                )
            )
            if job is None:
                fence.mark_lost("claim_not_current")
                return
            job_type = job.job_type
            raw_input = job.input_json
            retry_safe = job.retry_safe
            attempt_count = job.attempt_count
            max_attempts = job.max_attempts

        error: Exception | None = None
        if job_type == DELEGATED_CHILD_JOB_TYPE:
            authorization = fence.delegated_authorization
            if (
                not isinstance(authorization, DelegatedChildExecutionAuthorization)
                or fence.delegated_claim != (authorization.claim_token, authorization.claim_generation)
                or fence.delegated_identity != (
                    authorization.request_id,
                    authorization.delegation_id,
                    authorization.task_id,
                    authorization.execution_id,
                )
            ):
                handler = None
            else:
                handler = lambda payload, factory, current_fence: self._execute_delegated_child_task(
                    payload, factory, current_fence, authorization,
                )
        else:
            parent_resume = None
            if job_type == "agent_task_execution":
                with self.session_factory() as db:
                    parent_resume = db.scalar(select(AgentParentResume).where(
                        AgentParentResume.parent_job_id == job_id,
                        AgentParentResume.owner_id == owner_id,
                        AgentParentResume.state == "running",
                        AgentParentResume.worker_generation == generation,
                    ))
            if parent_resume is not None:
                resume_authorization = authorize_claimed_parent_resume(
                    self.session_factory,
                    job_id=job_id,
                    owner_id=owner_id,
                    worker_token=token,
                    job_generation=generation,
                    registry=self.agent_registry,
                )
                handler = lambda payload, factory, current_fence: self._execute_parent_resume_task(
                    payload, factory, current_fence, resume_authorization,
                )
            else:
                handler = self.handlers.get(job_type)
        if handler is None:
            error = JobExecutionError("unsupported_job_type", "This job type is not supported.")
        else:
            try:
                payload = json.loads(raw_input)
                if not isinstance(payload, dict):
                    raise JobExecutionError("invalid_payload", "Stored job input failed validation.")
                fence.assert_owned()
                handler(payload, self.session_factory, fence)
                if fence.loss_reason == "parent_yielded":
                    if self._confirm_parent_yield(job_id, owner_id, generation):
                        return
                    raise ExecutionFenceLost("Parent yield did not persist a complete fenced state.")
                fence.assert_owned()
            except Exception as exc:
                error = exc

        if isinstance(error, ExecutionFenceLost) or fence.lost.is_set():
            if not fence.lost.is_set():
                fence.mark_lost("lease_or_task_fence_lost")
            if job_type == "agent_task_execution" and fence.loss_reason in {
                "database_error", "heartbeat_error", "checkpoint_database_error"
            }:
                # Ownership could not be established because storage failed. Leave
                # the running claim for expiry recovery; never convert uncertainty
                # into a stale worker's terminal write.
                return

            now = utcnow()
            with self.session_factory() as db:
                cancelled = db.execute(
                    update(BackgroundJob)
                    .where(
                        BackgroundJob.id == job_id, BackgroundJob.owner_id == owner_id,
                        BackgroundJob.state == "running", BackgroundJob.worker_token == token,
                        BackgroundJob.ownership_generation == generation,
                        BackgroundJob.cancellation_requested_at.is_not(None),
                    )
                    .values(state="cancelled", updated_at=now, completed_at=now,
                            worker_token=None, lease_expires_at=None, next_retry_at=None,
                            error_classification="cancelled", error_summary="Cancellation reached a cooperative boundary.")
                )
                if cancelled.rowcount == 1:
                    if job_type == DELEGATED_CHILD_JOB_TYPE:
                        self._finalize_delegated_records(
                            db, fence, "cancelled", "cancelled", "Cancellation reached a cooperative boundary.", now,
                        )
                        self._record_plan_child_outcome(db, fence, "cancelled", "cancelled")
                    elif job_type == "agent_task_execution":
                        self._settle_parent_resume_for_job(
                            db, job_id=job_id, owner_id=owner_id, generation=generation,
                            status="cancelled", classification="cancelled", now=now,
                        )
                        record_plan_root_outcome(
                            db, job_id=job_id, owner_id=owner_id, status="cancelled", classification="cancelled",
                        )
                    db.add(BackgroundJobEvent(job_id=job_id, owner_id=owner_id, event_type="cancelled", detail="Cancellation reached a cooperative boundary."))
                    db.commit()
                    return
                if fence.loss_reason == "shutdown_requested":
                    shutdown_cancel = db.execute(
                        update(BackgroundJob)
                        .where(
                            BackgroundJob.id == job_id,
                            BackgroundJob.owner_id == owner_id,
                            BackgroundJob.state == "running",
                            BackgroundJob.worker_token == token,
                            BackgroundJob.ownership_generation == generation,
                        )
                        .values(
                            state="cancelled", cancellation_requested_at=now, updated_at=now,
                            completed_at=now, worker_token=None, lease_expires_at=None,
                            next_retry_at=None, error_classification="cancelled",
                            error_summary="Worker shutdown reached a cooperative boundary.",
                        )
                    )
                    if shutdown_cancel.rowcount == 1:
                        if job_type == DELEGATED_CHILD_JOB_TYPE:
                            self._finalize_delegated_records(
                                db, fence, "cancelled", "cancelled_by_shutdown",
                                "Worker shutdown reached a cooperative boundary.", now,
                            )
                            self._record_plan_child_outcome(db, fence, "cancelled", "cancelled_by_shutdown")
                        elif job_type == "agent_task_execution":
                            self._settle_parent_resume_for_job(
                                db, job_id=job_id, owner_id=owner_id, generation=generation,
                                status="cancelled", classification="worker_shutdown", now=now,
                            )
                            record_plan_root_outcome(
                                db, job_id=job_id, owner_id=owner_id,
                                status="cancelled", classification="worker_shutdown",
                            )
                        db.add(BackgroundJobEvent(
                            job_id=job_id, owner_id=owner_id, event_type="cancelled_by_shutdown",
                            detail="Worker shutdown reached a cooperative boundary.",
                        ))
                        db.commit()
                        return
                if isinstance(error, ExecutionTimedOut) or fence.loss_reason == "execution_timeout":
                    timeout_classification = "execution_timeout"
                    timeout_summary = "Job exceeded its cooperative execution time limit; no automatic retry was scheduled."
                else:
                    timeout_classification = "execution_fence_lost"
                    timeout_summary = "Execution ownership was lost; no further actions were dispatched."
                changed = db.execute(
                    update(BackgroundJob)
                    .where(
                        BackgroundJob.id == job_id,
                        BackgroundJob.owner_id == owner_id,
                        BackgroundJob.state == "running",
                        BackgroundJob.worker_token == token,
                        BackgroundJob.ownership_generation == generation,
                        BackgroundJob.lease_expires_at > now,
                    )
                    .values(
                        state="failed",
                        updated_at=now,
                        completed_at=now,
                        worker_token=None,
                        lease_expires_at=None,
                        error_classification=timeout_classification,
                        error_summary=timeout_summary,
                    )
                )
                if changed.rowcount == 1:
                    if job_type == DELEGATED_CHILD_JOB_TYPE:
                        self._finalize_delegated_records(
                            db, fence, "failed", timeout_classification, timeout_summary, now,
                        )
                        self._record_plan_child_outcome(db, fence, "failed", timeout_classification)
                    elif job_type == "agent_task_execution":
                        self._settle_parent_resume_for_job(
                            db, job_id=job_id, owner_id=owner_id, generation=generation,
                            status="failed", classification=timeout_classification, now=now,
                        )
                        record_plan_root_outcome(
                            db, job_id=job_id, owner_id=owner_id,
                            status="failed", classification=timeout_classification,
                        )
                    db.add(
                        BackgroundJobEvent(
                            job_id=job_id,
                            owner_id=owner_id,
                        event_type=timeout_classification,
                        detail=timeout_classification,
                        )
                    )
                    db.commit()
                else:
                    db.rollback()
            return

        now = utcnow()
        safe_retry = (
            isinstance(error, JobExecutionError)
            and error.retryable
            and retry_safe
            and attempt_count < min(max_attempts, self.max_attempts)
        )
        if error is None:
            target = "succeeded"
            classification = ""
            summary = ""
            event_type = "succeeded"
            retry_at = None
        elif isinstance(error, JobExecutionError) and error.classification == "cancelled_or_stopped":
            target = "cancelled"
            classification = error.classification
            summary = error.safe_summary
            event_type = "cancelled"
            retry_at = None
        elif safe_retry:
            target = "retry_wait"
            classification = error.classification
            summary = error.safe_summary
            event_type = "retry_scheduled"
            retry_at = now + timedelta(seconds=self._retry_delay(attempt_count))
        else:
            target = "failed"
            classification = error.classification if isinstance(error, JobExecutionError) else type(error).__name__[:60]
            summary = error.safe_summary if isinstance(error, JobExecutionError) else "Job failed; details were omitted from persistent logs."
            event_type = "failed"
            retry_at = None

        with self.session_factory() as db:
            result = db.execute(
                update(BackgroundJob)
                .where(
                    BackgroundJob.id == job_id,
                    BackgroundJob.owner_id == owner_id,
                    BackgroundJob.state == "running",
                    BackgroundJob.worker_token == token,
                    BackgroundJob.ownership_generation == generation,
                    BackgroundJob.lease_expires_at > now,
                    BackgroundJob.cancellation_requested_at.is_(None),
                )
                .values(
                    state=target,
                    updated_at=now,
                    completed_at=None if target == "retry_wait" else now,
                    worker_token=None,
                    lease_expires_at=None,
                    next_retry_at=retry_at,
                    error_classification=classification,
                    error_summary=summary,
                )
            )
            if result.rowcount == 1:
                if job_type == DELEGATED_CHILD_JOB_TYPE and target in {"failed", "cancelled"}:
                    self._finalize_delegated_records(
                        db, fence, target, classification, summary, now,
                    )
                if job_type == DELEGATED_CHILD_JOB_TYPE:
                    self._record_plan_child_outcome(db, fence, target, classification)
                elif job_type == "agent_task_execution":
                    self._settle_parent_resume_for_job(
                        db, job_id=job_id, owner_id=owner_id, generation=generation,
                        status=target, classification=classification, now=now,
                    )
                    record_plan_root_outcome(
                        db, job_id=job_id, owner_id=owner_id,
                        status=target, classification=classification,
                    )
                db.add(
                    BackgroundJobEvent(
                        job_id=job_id,
                        owner_id=owner_id,
                        event_type=event_type,
                        detail=classification or "Job completed.",
                    )
                )
                db.commit()
            else:
                db.rollback()
                self._finalize_cancel_if_requested(job_id, owner_id, token, generation)
                fence.mark_lost("completion_fence_rejected")

    def _confirm_parent_yield(self, job_id: str, owner_id: str, generation: int) -> bool:
        """Recognize the committed yield written by admit_children as a clean boundary."""
        with self.session_factory() as db:
            job = db.get(BackgroundJob, job_id)
            if (
                job is None or job.owner_id != owner_id or job.state != "waiting_children"
                or job.ownership_generation != generation or job.worker_token is not None
            ):
                return False
            execution = db.scalar(select(AgentExecution).where(
                AgentExecution.job_id == job_id,
                AgentExecution.owner_id == owner_id,
                AgentExecution.status == "waiting_children",
                AgentExecution.ownership_generation == generation,
            ))
            if execution is None:
                return False
            task = db.scalar(select(AgentTask).where(
                AgentTask.id == execution.task_id,
                AgentTask.owner_id == owner_id,
                AgentTask.last_execution_id == execution.id,
                AgentTask.status == "waiting_children",
                AgentTask.execution_token.is_(None),
            ))
            checkpoint = db.scalar(select(AgentExecutionCheckpoint).where(
                AgentExecutionCheckpoint.execution_id == execution.id,
                AgentExecutionCheckpoint.owner_id == owner_id,
                AgentExecutionCheckpoint.job_id == job_id,
                AgentExecutionCheckpoint.task_id == execution.task_id,
                AgentExecutionCheckpoint.version == execution.checkpoint_version,
                AgentExecutionCheckpoint.phase == "waiting_child",
            ))
            if task is None or checkpoint is None or checkpoint.delegation_request_id is None:
                return False
            request = db.get(AgentDelegationRequest, checkpoint.delegation_request_id)
            return bool(
                request is not None and request.owner_id == owner_id
                and request.parent_execution_id == execution.id
                and request.parent_task_id == task.id
                and request.parent_job_id == job_id
                and request.parent_checkpoint_version + 1 == checkpoint.version
                and request.status == "admitted"
            )

    def _finalize_delegated_records(
        self,
        db: Session,
        fence: JobLeaseFence,
        status: str,
        classification: str,
        summary: str,
        now: datetime,
    ) -> None:
        identity = fence.delegated_identity
        if identity is None or status not in {"failed", "cancelled"}:
            return
        _request_id, delegation_id, task_id, execution_id = identity
        edge = db.get(AgentDelegation, delegation_id)
        task = db.get(AgentTask, task_id)
        execution = db.get(AgentExecution, execution_id)
        if (
            edge is None
            or edge.owner_id != fence.owner_id
            or edge.child_job_id != fence.job_id
            or edge.child_task_id != task_id
            or edge.child_execution_id != execution_id
            or task is None
            or task.owner_id != fence.owner_id
            or task.last_execution_id != execution_id
            or execution is None
            or execution.owner_id != fence.owner_id
            or execution.task_id != task_id
            or execution.job_id != fence.job_id
        ):
            return
        if task.status in {"planned", "awaiting_approval"} and task.execution_token is None:
            db.execute(update(AgentTask).where(
                AgentTask.id == task_id,
                AgentTask.owner_id == fence.owner_id,
                AgentTask.last_execution_id == execution_id,
                AgentTask.status == task.status,
                AgentTask.execution_token.is_(None),
            ).values(
                status=status,
                requires_approval=False,
                result_summary=summary,
                updated_at=now,
            ))
        expected_execution_generations = (0, fence.generation)
        db.execute(update(AgentExecution).where(
            AgentExecution.id == execution_id,
            AgentExecution.owner_id == fence.owner_id,
            AgentExecution.task_id == task_id,
            AgentExecution.job_id == fence.job_id,
            AgentExecution.ownership_generation.in_(expected_execution_generations),
            AgentExecution.status.in_(("admitted", "running", "recovery_required")),
        ).values(
            status=status,
            error_classification=classification[:60],
            completed_at=now,
        ))

    def _settle_parent_resume_for_job(
        self,
        db: Session,
        *,
        job_id: str,
        owner_id: str,
        generation: int,
        status: str,
        classification: str,
        now: datetime,
    ) -> None:
        resume = db.scalar(select(AgentParentResume).where(
            AgentParentResume.parent_job_id == job_id,
            AgentParentResume.owner_id == owner_id,
            AgentParentResume.state == "running",
            AgentParentResume.worker_generation == generation,
        ))
        if resume is None:
            return
        if status == "retry_wait":
            changed = db.execute(update(AgentParentResume).where(
                AgentParentResume.id == resume.id,
                AgentParentResume.state == "running",
                AgentParentResume.worker_generation == generation,
            ).values(
                state="queued", worker_generation=0, error_classification=classification[:60], updated_at=now,
            ))
            if changed.rowcount != 1:
                raise SQLAlchemyError("Parent resume intent could not return to its queued state.")
            return
        if status == "succeeded":
            raise SQLAlchemyError("Parent job completed without a durable successful resume checkpoint.")
        if status not in {"failed", "cancelled"}:
            return
        task = db.scalar(select(AgentTask).where(
            AgentTask.id == resume.parent_task_id, AgentTask.owner_id == owner_id,
        ))
        execution = db.scalar(select(AgentExecution).where(
            AgentExecution.id == resume.parent_execution_id, AgentExecution.owner_id == owner_id,
        ))
        if (
            task is not None and execution is not None
            and execution.status in {"waiting_children", "running", "recovery_required"}
        ):
            self._finalize_parent_resume_recovery(
                db, resume, owner_id=owner_id, job_id=job_id, generation=generation,
                task=task, execution=execution, status=status, classification=classification, now=now,
            )
            return
        changed = db.execute(update(AgentParentResume).where(
            AgentParentResume.id == resume.id,
            AgentParentResume.state == "running",
            AgentParentResume.worker_generation == generation,
        ).values(
            state=status,
            error_classification=classification[:60],
            updated_at=now,
            completed_at=now,
        ))
        if changed.rowcount != 1:
            raise SQLAlchemyError("Parent resume terminal outcome lost its compare-and-set.")

    def _finalize_parent_resume_recovery(
        self,
        db: Session,
        resume: AgentParentResume,
        *,
        owner_id: str,
        job_id: str,
        generation: int,
        task: AgentTask | None,
        execution: AgentExecution | None,
        status: str,
        classification: str,
        now: datetime,
    ) -> None:
        if status not in {"failed", "cancelled"}:
            raise ValueError("Parent resume recovery only terminalizes failed or cancelled work.")
        if task is not None and execution is not None:
            checkpoint_version = execution.checkpoint_version + 1
            changed = db.execute(update(AgentExecution).where(
                AgentExecution.id == execution.id,
                AgentExecution.owner_id == owner_id,
                AgentExecution.task_id == task.id,
                AgentExecution.job_id == job_id,
                AgentExecution.checkpoint_version == execution.checkpoint_version,
                AgentExecution.status.in_(("waiting_children", "running", "recovery_required")),
            ).values(
                status=status,
                ownership_generation=generation,
                checkpoint_version=checkpoint_version,
                error_classification=classification[:60],
                completed_at=now,
            ))
            if changed.rowcount != 1:
                raise SQLAlchemyError("Parent execution recovery CAS failed.")
            task_changed = db.execute(update(AgentTask).where(
                AgentTask.id == task.id,
                AgentTask.owner_id == owner_id,
                AgentTask.last_execution_id == execution.id,
                AgentTask.status == task.status,
                AgentTask.execution_generation == task.execution_generation,
                AgentTask.execution_token == task.execution_token if task.execution_token is not None
                else AgentTask.execution_token.is_(None),
            ).values(
                status=status,
                requires_approval=False,
                execution_owner_id=None,
                execution_token=None,
                execution_lease_expires_at=None,
                result_summary="Parent resumption stopped after lease recovery; no child result was treated as successful.",
                updated_at=now,
            ))
            if task_changed.rowcount != 1:
                raise SQLAlchemyError("Parent task recovery CAS failed.")
            db.add(AgentExecutionCheckpoint(
                owner_id=owner_id,
                job_id=job_id,
                task_id=task.id,
                execution_id=execution.id,
                version=checkpoint_version,
                ownership_generation=generation,
                reservation_generation=task.execution_generation,
                phase="terminal",
                next_step_index=0,
                active_step_id=None,
                task_steps_sha256=hashlib.sha256((task.steps_json or "[]").encode("utf-8")).hexdigest(),
                delegation_request_id=resume.request_id,
                created_at=now,
            ))
        resume_changed = db.execute(update(AgentParentResume).where(
            AgentParentResume.id == resume.id,
            AgentParentResume.owner_id == owner_id,
            AgentParentResume.parent_job_id == job_id,
            AgentParentResume.state == "running",
            AgentParentResume.worker_generation == generation,
        ).values(
            state=status,
            worker_generation=generation,
            error_classification=classification[:60],
            updated_at=now,
            completed_at=now,
        ))
        if resume_changed.rowcount != 1:
            raise SQLAlchemyError("Parent resume intent recovery CAS failed.")

    def _execute_delegated_child_task(
        self,
        payload: dict[str, Any],
        session_factory: sessionmaker[Session],
        fence: JobLeaseFence,
        authorization: DelegatedChildExecutionAuthorization,
    ) -> None:
        task_id = payload.get("task_id")
        approval_ids = payload.get("approval_ids", [])
        if (
            set(payload) != {"task_id", "approval_ids"}
            or task_id != authorization.task_id
            or not isinstance(task_id, str)
            or approval_ids != []
        ):
            raise JobExecutionError("invalid_payload", "Stored delegated child input failed validation.")
        fence.assert_owned()
        with session_factory() as db:
            orchestrator = AgentOrchestrator(db, get_router(), registry=self.agent_registry)
            try:
                asyncio.run(orchestrator.plan_delegated_child(
                    task_id,
                    authorization=authorization,
                    execution_fence=fence,
                ))
            except PermissionError as exc:
                raise JobExecutionError("delegated_child_plan_denied", str(exc), retryable=False) from exc
            task = orchestrator.execute(
                task_id,
                owner_id=authorization.owner_id,
                execution_fence=fence,
                delegated_authorization=authorization,
            )
            if task is None:
                raise JobExecutionError("task_missing", "The delegated child task no longer exists.")
            if task.status == "cancelled":
                raise JobExecutionError(
                    "cancelled_or_stopped",
                    "Delegated child execution was blocked or cancelled by current security state.",
                )
            if task.status != "completed":
                raise JobExecutionError(
                    "delegated_child_failed",
                    "Delegated child execution did not complete successfully.",
                )

    def _execute_parent_resume_task(
        self,
        payload: dict[str, Any],
        session_factory: sessionmaker[Session],
        fence: JobLeaseFence,
        authorization: ParentResumeAuthorization,
    ) -> None:
        task_id = payload.get("task_id")
        approval_ids = payload.get("approval_ids", [])
        if (
            set(payload) != {"task_id", "approval_ids"}
            or task_id != authorization.parent_task_id
            or not isinstance(task_id, str)
            or not isinstance(approval_ids, list)
            or len(approval_ids) > 6
            or any(not isinstance(value, str) or len(value) != 36 for value in approval_ids)
        ):
            raise JobExecutionError("invalid_parent_resume_payload", "Persisted parent resume input failed validation.")
        fence.assert_owned()
        with session_factory() as db:
            orchestrator = AgentOrchestrator(db, get_router(), registry=self.agent_registry)
            task = orchestrator.execute(
                task_id,
                approval_ids=approval_ids,
                owner_id=authorization.owner_id,
                execution_fence=fence,
                parent_resume_authorization=authorization,
            )
            if task is None:
                raise JobExecutionError("parent_task_missing", "The yielded parent task is unavailable.")
            if task.status == "cancelled":
                raise JobExecutionError("cancelled_or_stopped", "Parent resume was cancelled or blocked by current security state.")
            if task.status != "completed":
                raise JobExecutionError("parent_resume_failed", "Parent execution did not complete successfully.")

    def _finalize_cancel_if_requested(self, job_id: str, owner_id: str, token: str, generation: int) -> None:
        now = utcnow()
        with self.session_factory() as db:
            changed = db.execute(
                update(BackgroundJob)
                .where(
                    BackgroundJob.id == job_id, BackgroundJob.owner_id == owner_id,
                    BackgroundJob.state == "running", BackgroundJob.worker_token == token,
                    BackgroundJob.ownership_generation == generation,
                    BackgroundJob.cancellation_requested_at.is_not(None),
                )
                .values(state="cancelled", updated_at=now, completed_at=now,
                        worker_token=None, lease_expires_at=None, next_retry_at=None,
                        error_classification="cancelled", error_summary="Cancellation arrived before job completion was committed.")
            )
            if changed.rowcount == 1:
                db.add(BackgroundJobEvent(job_id=job_id, owner_id=owner_id, event_type="cancelled", detail="Cancellation won completion race."))
                db.commit()

    def _request_cancel(self, job_id: str, owner_id: str) -> None:
        now = utcnow()
        with self.session_factory() as db:
            db.execute(
                update(BackgroundJob)
                .where(BackgroundJob.id == job_id, BackgroundJob.owner_id == owner_id,
                       BackgroundJob.state == "running", BackgroundJob.cancellation_requested_at.is_(None))
                .values(cancellation_requested_at=now, updated_at=now)
            )
            db.commit()

    def _retry_delay(self, attempt: int) -> float:
        ceiling = min(self.retry_max_seconds, self.retry_base_seconds * (2 ** max(0, attempt - 1)))
        return min(self.retry_max_seconds, ceiling + max(0.0, self.jitter(ceiling * 0.2)))
