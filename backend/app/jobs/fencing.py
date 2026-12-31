from __future__ import annotations

from collections.abc import Callable
from datetime import datetime, timedelta
from time import monotonic
from threading import Event

from sqlalchemy import select, text, update
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session, sessionmaker

from app.jobs.service import utcnow
from app.models.entities import AgentDelegationJobClaim, AgentTask, BackgroundJob
from app.tools.execution_fence import ExecutionCancelled, ExecutionFenceLost, ExecutionTimedOut


class JobLeaseFence:
    """Monotonic generation + token fence checked at each tool dispatch boundary."""

    def __init__(
        self,
        session_factory: sessionmaker[Session],
        *,
        job_id: str,
        owner_id: str,
        worker_token: str,
        generation: int,
        lease_seconds: int,
        timeout_seconds: float = 900.0,
        delegated_claim: tuple[str, int] | None = None,
        delegated_identity: tuple[str, str, str, str] | None = None,
        delegated_authorization: object | None = None,
    ) -> None:
        self.session_factory = session_factory
        self.job_id = job_id
        self.owner_id = owner_id
        self.worker_token = worker_token
        self.generation = generation
        self.lease_seconds = lease_seconds
        self.delegated_claim = delegated_claim
        self.delegated_identity = delegated_identity
        self.delegated_authorization = delegated_authorization
        self.lease_expires_at: datetime | None = None
        self.timeout_seconds = max(0.1, timeout_seconds)
        self.deadline_monotonic = monotonic() + self.timeout_seconds
        self.lost = Event()
        self.loss_reason = ""
        self._task_fence: Callable[[], None] | None = None
        self._task_reservation: tuple[str, str, str, int] | None = None
        self._delegated_lineage_validator: Callable[[], None] | None = None
        self._parent_resume_validator: Callable[[], None] | None = None

    def bind_task_fence(self, task_fence: Callable[[], None] | None) -> None:
        self._task_fence = task_fence

    def bind_task_reservation(self, reservation=None) -> None:
        self._task_reservation = (
            None
            if reservation is None
            else (reservation.task_id, reservation.owner_id, reservation.token, reservation.generation)
        )

    def bind_delegated_lineage_validator(self, validator: Callable[[], None] | None) -> None:
        self._delegated_lineage_validator = validator

    def bind_parent_resume_validator(self, validator: Callable[[], None] | None) -> None:
        self._parent_resume_validator = validator

    def __call__(self) -> None:
        self.assert_owned()

    def mark_lost(self, reason: str) -> None:
        self.loss_reason = reason[:120]
        self.lost.set()

    def assert_owned(self) -> None:
        if self.lost.is_set():
            if self.loss_reason == "cancel_requested":
                raise ExecutionCancelled("Owner cancellation reached a cooperative execution boundary.")
            if self.loss_reason == "shutdown_requested":
                raise ExecutionCancelled("Worker shutdown reached a cooperative execution boundary.")
            if self.loss_reason == "execution_timeout":
                raise ExecutionTimedOut("Job execution exceeded its configured time limit.")
            raise ExecutionFenceLost("Job ownership is uncertain; action dispatch stopped.")
        if monotonic() >= self.deadline_monotonic:
            self.mark_lost("execution_timeout")
            raise ExecutionTimedOut("Job execution exceeded its configured time limit.")
        try:
            with self.session_factory() as db:
                # SQLite serializes this writer transaction before either lease is
                # renewed. Compute the shared expiry only after acquiring it.
                db.execute(text("BEGIN IMMEDIATE"))
                now = utcnow()
                lease_expires_at = now + timedelta(seconds=self.lease_seconds)
                result = db.execute(
                    update(BackgroundJob)
                    .where(
                        BackgroundJob.id == self.job_id,
                        BackgroundJob.owner_id == self.owner_id,
                        BackgroundJob.state == "running",
                        BackgroundJob.worker_token == self.worker_token,
                        BackgroundJob.ownership_generation == self.generation,
                        BackgroundJob.lease_expires_at > now,
                        BackgroundJob.cancellation_requested_at.is_(None),
                    )
                    .values(lease_expires_at=lease_expires_at, updated_at=now)
                )
                delegated_claim_lost = False
                if result.rowcount != 1:
                    db.rollback()
                    cancellation_requested = db.scalar(
                        select(BackgroundJob.id).where(
                            BackgroundJob.id == self.job_id,
                            BackgroundJob.owner_id == self.owner_id,
                            BackgroundJob.state == "running",
                            BackgroundJob.worker_token == self.worker_token,
                            BackgroundJob.ownership_generation == self.generation,
                            BackgroundJob.cancellation_requested_at.is_not(None),
                        )
                    ) is not None
                elif self._task_reservation is not None:
                    task_id, task_owner_id, task_token, task_generation = self._task_reservation
                    task_result = db.execute(
                        update(AgentTask)
                        .where(
                            AgentTask.id == task_id,
                            AgentTask.owner_id == task_owner_id,
                            AgentTask.status == "running",
                            AgentTask.execution_owner_id == task_owner_id,
                            AgentTask.execution_token == task_token,
                            AgentTask.execution_generation == task_generation,
                            AgentTask.execution_lease_expires_at > now,
                        )
                        .values(execution_lease_expires_at=lease_expires_at, updated_at=now)
                    )
                    if task_result.rowcount != 1:
                        db.rollback()
                        cancellation_requested = False
                        result = None
                if result is not None and result.rowcount == 1 and self.delegated_claim is not None:
                    claim_token, claim_generation = self.delegated_claim
                    claim_result = db.execute(
                        update(AgentDelegationJobClaim)
                        .where(
                            AgentDelegationJobClaim.job_id == self.job_id,
                            AgentDelegationJobClaim.owner_id == self.owner_id,
                            AgentDelegationJobClaim.claim_token == claim_token,
                            AgentDelegationJobClaim.claim_generation == claim_generation,
                            AgentDelegationJobClaim.authorized_at.is_not(None),
                            AgentDelegationJobClaim.authorized_at <= now,
                            AgentDelegationJobClaim.authorized_claim_token == claim_token,
                            AgentDelegationJobClaim.authorized_claim_generation == claim_generation,
                            AgentDelegationJobClaim.lease_expires_at > now,
                        )
                        .values(lease_expires_at=lease_expires_at, updated_at=now)
                    )
                    if claim_result.rowcount != 1:
                        db.rollback()
                        result = None
                        delegated_claim_lost = True
                if result is not None and result.rowcount == 1:
                    db.commit()
        except SQLAlchemyError as exc:
            self.mark_lost("database_error")
            raise ExecutionFenceLost("Unable to verify job ownership; action dispatch stopped.") from exc
        if result is None or result.rowcount != 1:
            if delegated_claim_lost:
                self.mark_lost("delegated_claim_lost")
                raise ExecutionFenceLost("Delegated child claim authorization is no longer current.")
            if cancellation_requested:
                self.mark_lost("cancel_requested")
                raise ExecutionCancelled("Owner cancellation reached a cooperative execution boundary.")
            self.mark_lost("lease_or_task_generation_mismatch")
            raise ExecutionFenceLost("Job lease or AgentTask reservation is no longer current.")
        self.lease_expires_at = lease_expires_at
        if self.delegated_claim is not None:
            validator = self._delegated_lineage_validator
            if validator is not None:
                try:
                    validator()
                except ExecutionFenceLost:
                    self.mark_lost("delegated_lineage_lost")
                    raise
        if self._parent_resume_validator is not None:
            try:
                self._parent_resume_validator()
            except ExecutionFenceLost:
                self.mark_lost("parent_resume_provenance_lost")
                raise
        if self._task_fence is not None and self._task_reservation is None:
            try:
                self._task_fence()
            except ExecutionFenceLost:
                self.mark_lost("agent_task_reservation_lost")
                raise

    def heartbeat(self) -> bool:
        try:
            self.assert_owned()
            return True
        except ExecutionFenceLost:
            return False
