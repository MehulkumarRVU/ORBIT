from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
from uuid import uuid4

from sqlalchemy import exists, or_, update
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.jobs.service import utcnow
from app.models.entities import AgentDelegation, AgentTask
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
