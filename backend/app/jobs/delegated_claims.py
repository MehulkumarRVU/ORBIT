from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import datetime, timedelta
from uuid import uuid4

from sqlalchemy import func, or_, select, text, update
from sqlalchemy.orm import Session, sessionmaker

from app.agents.delegation import (
    AdmittedChild,
    DelegationAdmissionError,
    _assert_persisted_parent_lineage,
    _validate_persisted_batch,
)
from app.agents.registry import AgentRegistry
from app.agents.plan_execution import record_plan_event, validate_plan_child_admission
from app.core.config import get_settings
from app.jobs.service import _event, utcnow
from app.models.entities import (
    AgentDelegation,
    AgentDelegationJobClaim,
    AgentDelegationRequest,
    AgentExecution,
    BackgroundJob,
    SystemControlState,
)
from app.security.authority import SecurityAuthority
from app.tools.execution_fence import ExecutionFenceLost


class DelegatedChildClaimError(ValueError):
    """Safe rejection of an invalid or already-owned child-job claim."""


@dataclass(frozen=True, slots=True)
class DelegatedChildJobClaim:
    job_id: str
    owner_id: str
    request_id: str
    delegation_id: str
    task_id: str
    execution_id: str
    token: str
    generation: int
    lease_expires_at: datetime


@dataclass(frozen=True, slots=True)
class DelegatedChildExecutionAuthorization:
    job_id: str
    owner_id: str
    request_id: str
    delegation_id: str
    task_id: str
    execution_id: str
    claim_token: str
    claim_generation: int
    authorized_at: datetime
    privacy_ceiling: str
    provider_preference: str
    allowed_tool_categories: tuple[str, ...]
    allowed_tool_ids: tuple[str, ...]
    context_access: str


@dataclass(frozen=True, slots=True)
class DelegatedChildWorkerClaim:
    job_id: str
    owner_id: str
    worker_token: str
    job_generation: int
    lease_expires_at: datetime
    claim_token: str
    claim_generation: int
    request_id: str
    delegation_id: str
    task_id: str
    execution_id: str
    authorization: DelegatedChildExecutionAuthorization


def _load_queued_claim_job(db: Session, *, job_id: str, owner_id: str, now: datetime) -> BackgroundJob:
    job = db.scalar(select(BackgroundJob).where(
        BackgroundJob.id == job_id,
        BackgroundJob.owner_id == owner_id,
        BackgroundJob.job_type == "delegated_agent_task_execution",
        BackgroundJob.state == "queued",
        BackgroundJob.cancellation_requested_at.is_(None),
        or_(BackgroundJob.scheduled_at.is_(None), BackgroundJob.scheduled_at <= now),
        or_(BackgroundJob.next_retry_at.is_(None), BackgroundJob.next_retry_at <= now),
    ))
    if job is None:
        raise DelegatedChildClaimError("Delegated child job is unavailable to this owner.")
    return job


def _validate_claim_lineage(
    db: Session, *, job: BackgroundJob, owner_id: str, registry: AgentRegistry,
) -> tuple[AgentDelegationRequest, AgentDelegation, AdmittedChild]:
    edges = list(db.scalars(select(AgentDelegation).where(
        AgentDelegation.child_job_id == job.id,
    )).all())
    if len(edges) != 1:
        raise DelegatedChildClaimError("Delegated child job must have exactly one persisted lineage edge.")
    edge = edges[0]
    request = db.get(AgentDelegationRequest, edge.request_id)
    if request is None or edge.owner_id != owner_id or request.owner_id != owner_id:
        raise DelegatedChildClaimError("Delegated child job lineage is unavailable to this owner.")

    try:
        children = _validate_persisted_batch(db, request, registry=registry)
    except DelegationAdmissionError as exc:
        raise DelegatedChildClaimError("Delegated child batch lineage is invalid.") from exc
    target = next((child for child in children if child.job_id == job.id), None)
    if (
        target is None
        or target.delegation_id != edge.id
        or target.task_id != edge.child_task_id
        or target.execution_id != edge.child_execution_id
    ):
        raise DelegatedChildClaimError("Delegated child job identity is inconsistent.")

    parent = db.scalar(select(AgentExecution).where(
        AgentExecution.id == request.parent_execution_id,
        AgentExecution.owner_id == owner_id,
    ))
    if parent is None:
        raise DelegatedChildClaimError("Delegated child parent execution is unavailable.")
    try:
        _assert_persisted_parent_lineage(
            db,
            parent,
            root_id=parent.root_execution_id or parent.id,
            registry=registry,
        )
    except DelegationAdmissionError as exc:
        raise DelegatedChildClaimError("Delegated child parent lineage is invalid.") from exc
    try:
        validate_plan_child_admission(db, request, edge, registry=registry)
    except PermissionError as exc:
        raise DelegatedChildClaimError("Approved plan child is stale or its dependencies are incomplete.") from exc
    return request, edge, target


def claim_delegated_child_job(
    session_factory: sessionmaker[Session],
    *,
    job_id: str,
    owner_id: str,
    registry: AgentRegistry,
    lease_seconds: int | None = None,
) -> DelegatedChildJobClaim:
    """Reserve an admitted child job without changing it to executable state.

    The ordinary JobWorker continues to exclude delegated child jobs. This
    operation persists a separate, generation-fenced claim lease; it does not
    reserve the AgentTask, create an execution checkpoint, or dispatch work.
    """
    configured_lease = get_settings().job_lease_seconds if lease_seconds is None else lease_seconds
    if isinstance(configured_lease, bool) or not isinstance(configured_lease, int):
        raise DelegatedChildClaimError("Child claim lease duration is invalid.")
    duration = max(10, min(configured_lease, 3600))
    token = str(uuid4())

    with session_factory() as db:
        try:
            db.execute(text("BEGIN IMMEDIATE"))
            now = utcnow()
            job = _load_queued_claim_job(db, job_id=job_id, owner_id=owner_id, now=now)

            control = db.get(SystemControlState, "global")
            if control is None or control.mode != "active":
                raise DelegatedChildClaimError("Emergency Stop is active or security state is unavailable.")
            decision = SecurityAuthority(db).authorize(
                "agent_runtime",
                resource_summary="delegated_child_job_claim",
                payload={"job_id": job.id},
                allow_daily_policy=False,
            )
            if not decision.allowed:
                raise DelegatedChildClaimError("SecurityAuthority denied the delegated child claim.")

            request, edge, target = _validate_claim_lineage(db, job=job, owner_id=owner_id, registry=registry)

            existing = db.get(AgentDelegationJobClaim, job.id)
            expires_at = now + timedelta(seconds=duration)
            if existing is None:
                claim = AgentDelegationJobClaim(
                    job_id=job.id,
                    owner_id=owner_id,
                    request_id=request.id,
                    delegation_id=edge.id,
                    task_id=edge.child_task_id,
                    execution_id=edge.child_execution_id,
                    claim_token=token,
                    claim_generation=1,
                    lease_expires_at=expires_at,
                    authorized_at=None,
                    authorized_claim_token=None,
                    authorized_claim_generation=None,
                    created_at=now,
                    updated_at=now,
                )
                db.add(claim)
                generation = 1
            else:
                if (
                    existing.owner_id != owner_id
                    or existing.request_id != request.id
                    or existing.delegation_id != edge.id
                    or existing.task_id != edge.child_task_id
                    or existing.execution_id != edge.child_execution_id
                ):
                    raise DelegatedChildClaimError("Persisted child claim identity is inconsistent.")
                if existing.lease_expires_at > now:
                    raise DelegatedChildClaimError("Delegated child job already has a live claim.")
                generation = existing.claim_generation + 1
                changed = db.execute(update(AgentDelegationJobClaim).where(
                    AgentDelegationJobClaim.job_id == job.id,
                    AgentDelegationJobClaim.owner_id == owner_id,
                    AgentDelegationJobClaim.request_id == request.id,
                    AgentDelegationJobClaim.delegation_id == edge.id,
                    AgentDelegationJobClaim.task_id == edge.child_task_id,
                    AgentDelegationJobClaim.execution_id == edge.child_execution_id,
                    AgentDelegationJobClaim.claim_generation == existing.claim_generation,
                    AgentDelegationJobClaim.lease_expires_at <= now,
                ).values(
                    claim_token=token,
                    claim_generation=generation,
                    lease_expires_at=expires_at,
                    authorized_at=None,
                    authorized_claim_token=None,
                    authorized_claim_generation=None,
                    updated_at=now,
                ))
                if changed.rowcount != 1:
                    raise DelegatedChildClaimError("Expired child claim ownership changed concurrently.")

            _event(db, job, "delegated_child_claimed", f"Reserved claim generation {generation}; execution remains disabled.")
            record_plan_event(
                db,
                request_id=request.id,
                owner_id=owner_id,
                event_type="subtask_claimed",
                detail={"ordinal": edge.child_ordinal, "claim_generation": generation},
            )
            db.commit()
            return DelegatedChildJobClaim(
                job_id=job.id,
                owner_id=owner_id,
                request_id=request.id,
                delegation_id=edge.id,
                task_id=edge.child_task_id,
                execution_id=edge.child_execution_id,
                token=token,
                generation=generation,
                lease_expires_at=expires_at,
            )
        except Exception:
            db.rollback()
            raise


def authorize_delegated_child_execution(
    session_factory: sessionmaker[Session],
    *,
    job_id: str,
    owner_id: str,
    claim_token: str,
    claim_generation: int,
    registry: AgentRegistry,
) -> DelegatedChildExecutionAuthorization:
    """Record idempotent authorization for a live claim without starting work."""
    if (
        not claim_token
        or len(claim_token) != 36
        or isinstance(claim_generation, bool)
        or not isinstance(claim_generation, int)
        or claim_generation < 1
    ):
        raise DelegatedChildClaimError("Child claim credentials are invalid.")

    with session_factory() as db:
        try:
            db.execute(text("BEGIN IMMEDIATE"))
            now = utcnow()
            job = _load_queued_claim_job(db, job_id=job_id, owner_id=owner_id, now=now)
            claim = db.get(AgentDelegationJobClaim, job.id)
            if (
                claim is None
                or claim.owner_id != owner_id
                or claim.claim_token != claim_token
                or claim.claim_generation != claim_generation
                or claim.lease_expires_at <= now
            ):
                raise DelegatedChildClaimError("Delegated child claim is expired, stale, or unavailable.")
            if claim.authorized_at is not None and (
                claim.authorized_claim_token != claim_token
                or claim.authorized_claim_generation != claim_generation
            ):
                raise DelegatedChildClaimError("Persisted authorization is not bound to this exact claim.")
            if claim.authorized_at is None and (
                claim.authorized_claim_token is not None
                or claim.authorized_claim_generation is not None
            ):
                raise DelegatedChildClaimError("Persisted child authorization is malformed.")

            request, edge, child = _validate_claim_lineage(
                db, job=job, owner_id=owner_id, registry=registry,
            )
            if (
                claim.request_id != request.id
                or claim.delegation_id != edge.id
                or claim.task_id != child.task_id
                or claim.execution_id != child.execution_id
            ):
                raise DelegatedChildClaimError("Delegated child claim lineage changed after claiming.")

            control = db.get(SystemControlState, "global")
            if control is None or control.mode != "active":
                raise DelegatedChildClaimError("Emergency Stop is active or security state is unavailable.")
            decision = SecurityAuthority(db).authorize(
                "agent_runtime",
                resource_summary="delegated_child_execution_authorization",
                payload={"job_id": job.id},
                allow_daily_policy=False,
            )
            if not decision.allowed:
                raise DelegatedChildClaimError("SecurityAuthority denied delegated child execution authorization.")

            # Recheck at the persistence boundary: full lineage and authority
            # validation can take time, and a claim must not be authorized after
            # its lease has expired.
            authorization_now = utcnow()
            if claim.lease_expires_at <= authorization_now:
                raise DelegatedChildClaimError("Delegated child claim expired during authorization.")

            authorized_at = claim.authorized_at
            if authorized_at is None:
                authorized_at = authorization_now
                changed = db.execute(update(AgentDelegationJobClaim).where(
                    AgentDelegationJobClaim.job_id == job.id,
                    AgentDelegationJobClaim.owner_id == owner_id,
                    AgentDelegationJobClaim.request_id == request.id,
                    AgentDelegationJobClaim.delegation_id == edge.id,
                    AgentDelegationJobClaim.task_id == child.task_id,
                    AgentDelegationJobClaim.execution_id == child.execution_id,
                    AgentDelegationJobClaim.claim_token == claim_token,
                    AgentDelegationJobClaim.claim_generation == claim_generation,
                    AgentDelegationJobClaim.lease_expires_at > authorization_now,
                    AgentDelegationJobClaim.authorized_at.is_(None),
                    AgentDelegationJobClaim.authorized_claim_token.is_(None),
                    AgentDelegationJobClaim.authorized_claim_generation.is_(None),
                ).values(
                    authorized_at=authorized_at,
                    authorized_claim_token=claim_token,
                    authorized_claim_generation=claim_generation,
                    updated_at=authorization_now,
                ))
                if changed.rowcount != 1:
                    raise DelegatedChildClaimError("Delegated child claim changed during authorization.")
                _event(
                    db, job, "delegated_child_authorized",
                    f"Authorization recorded for claim generation {claim_generation}; execution remains disabled.",
                )
                record_plan_event(
                    db,
                    request_id=request.id,
                    owner_id=owner_id,
                    event_type="subtask_authorized",
                    detail={"ordinal": edge.child_ordinal, "claim_generation": claim_generation},
                )

            categories = json.loads(edge.effective_tool_categories_json)
            if not isinstance(categories, list) or not all(isinstance(item, str) for item in categories):
                raise DelegatedChildClaimError("Delegated child execution scope is malformed.")
            db.commit()
            return DelegatedChildExecutionAuthorization(
                job_id=job.id,
                owner_id=owner_id,
                request_id=request.id,
                delegation_id=edge.id,
                task_id=child.task_id,
                execution_id=child.execution_id,
                claim_token=claim_token,
                claim_generation=claim_generation,
                authorized_at=authorized_at,
                privacy_ceiling=edge.privacy_ceiling,
                provider_preference=edge.provider_preference,
                allowed_tool_categories=tuple(categories),
                allowed_tool_ids=(),
                context_access=edge.context_access,
            )
        except Exception:
            db.rollback()
            raise


def claim_authorized_child_for_worker(
    session_factory: sessionmaker[Session],
    *,
    registry: AgentRegistry,
    worker_token: str,
    lease_seconds: int,
) -> DelegatedChildWorkerClaim | None:
    """Claim one already-authorized child using the sequential SQLite worker.

    This is a separate child-only path. The ordinary worker candidate query still
    excludes delegated jobs. Admission, claim, authorization and lineage are
    revalidated under BEGIN IMMEDIATE before the job enters running state.
    """
    now = utcnow()
    lease_until = now + timedelta(seconds=max(10, min(lease_seconds, 3600)))
    with session_factory() as db:
        try:
            db.execute(text("BEGIN IMMEDIATE"))
            row = db.execute(
                select(BackgroundJob, AgentDelegationJobClaim)
                .join(AgentDelegationJobClaim, AgentDelegationJobClaim.job_id == BackgroundJob.id)
                .where(
                    BackgroundJob.job_type == "delegated_agent_task_execution",
                    BackgroundJob.state == "queued",
                    BackgroundJob.attempt_count < BackgroundJob.max_attempts,
                    BackgroundJob.cancellation_requested_at.is_(None),
                    or_(BackgroundJob.scheduled_at.is_(None), BackgroundJob.scheduled_at <= now),
                    or_(BackgroundJob.next_retry_at.is_(None), BackgroundJob.next_retry_at <= now),
                    AgentDelegationJobClaim.authorized_at.is_not(None),
                    AgentDelegationJobClaim.authorized_at <= now,
                    AgentDelegationJobClaim.authorized_claim_token == AgentDelegationJobClaim.claim_token,
                    AgentDelegationJobClaim.authorized_claim_generation == AgentDelegationJobClaim.claim_generation,
                    AgentDelegationJobClaim.lease_expires_at > now,
                )
                .order_by(BackgroundJob.created_at, BackgroundJob.id)
                .limit(1)
            ).first()
            if row is None:
                db.rollback()
                return None
            job, claim = row
            request, edge, child = _validate_claim_lineage(
                db, job=job, owner_id=job.owner_id, registry=registry,
            )
            if (
                claim.owner_id != job.owner_id
                or claim.request_id != request.id
                or claim.delegation_id != edge.id
                or claim.task_id != child.task_id
                or claim.execution_id != child.execution_id
            ):
                raise DelegatedChildClaimError("Persisted child claim identity is inconsistent.")
            control = db.get(SystemControlState, "global")
            if control is None or control.mode != "active":
                raise DelegatedChildClaimError("Emergency Stop is active or security state is unavailable.")
            decision = SecurityAuthority(db).authorize(
                "agent_runtime",
                resource_summary="delegated_child_worker_claim",
                payload={"job_id": job.id},
                allow_daily_policy=False,
            )
            if not decision.allowed:
                raise DelegatedChildClaimError("SecurityAuthority denied delegated child execution.")

            generation = job.ownership_generation + 1
            claimed = db.execute(update(BackgroundJob).where(
                BackgroundJob.id == job.id,
                BackgroundJob.owner_id == job.owner_id,
                BackgroundJob.job_type == "delegated_agent_task_execution",
                BackgroundJob.state == "queued",
                BackgroundJob.attempt_count < BackgroundJob.max_attempts,
                BackgroundJob.ownership_generation == job.ownership_generation,
                BackgroundJob.cancellation_requested_at.is_(None),
                or_(BackgroundJob.scheduled_at.is_(None), BackgroundJob.scheduled_at <= now),
                or_(BackgroundJob.next_retry_at.is_(None), BackgroundJob.next_retry_at <= now),
            ).values(
                state="running",
                worker_token=worker_token,
                ownership_generation=generation,
                lease_expires_at=lease_until,
                started_at=func.coalesce(BackgroundJob.started_at, now),
                attempt_count=BackgroundJob.attempt_count + 1,
                next_retry_at=None,
                updated_at=now,
            ).execution_options(synchronize_session=False))
            if claimed.rowcount != 1:
                raise DelegatedChildClaimError("Delegated child job was claimed concurrently.")
            renewed = db.execute(update(AgentDelegationJobClaim).where(
                AgentDelegationJobClaim.job_id == job.id,
                AgentDelegationJobClaim.owner_id == job.owner_id,
                AgentDelegationJobClaim.claim_token == claim.claim_token,
                AgentDelegationJobClaim.claim_generation == claim.claim_generation,
                AgentDelegationJobClaim.authorized_at.is_not(None),
                AgentDelegationJobClaim.authorized_claim_token == claim.claim_token,
                AgentDelegationJobClaim.authorized_claim_generation == claim.claim_generation,
                AgentDelegationJobClaim.lease_expires_at > now,
            ).values(lease_expires_at=lease_until, updated_at=now).execution_options(synchronize_session=False))
            if renewed.rowcount != 1:
                raise DelegatedChildClaimError("Delegated child authorization expired during worker claim.")
            current = db.get(BackgroundJob, job.id, populate_existing=True)
            if current is None:
                raise DelegatedChildClaimError("Delegated child job disappeared during claim.")
            authorization = DelegatedChildExecutionAuthorization(
                job_id=job.id,
                owner_id=job.owner_id,
                request_id=request.id,
                delegation_id=edge.id,
                task_id=child.task_id,
                execution_id=child.execution_id,
                claim_token=claim.claim_token,
                claim_generation=claim.claim_generation,
                authorized_at=claim.authorized_at,
                privacy_ceiling=edge.privacy_ceiling,
                provider_preference=edge.provider_preference,
                allowed_tool_categories=tuple(json.loads(edge.effective_tool_categories_json)),
                allowed_tool_ids=(),
                context_access=edge.context_access,
            )
            _event(db, current, "delegated_child_execution_claimed", f"Claimed execution generation {generation}.")
            record_plan_event(
                db,
                request_id=request.id,
                owner_id=job.owner_id,
                event_type="subtask_started",
                detail={"ordinal": edge.child_ordinal, "worker_generation": generation},
            )
            db.commit()
            return DelegatedChildWorkerClaim(
                job_id=job.id,
                owner_id=job.owner_id,
                worker_token=worker_token,
                job_generation=generation,
                lease_expires_at=lease_until,
                claim_token=claim.claim_token,
                claim_generation=claim.claim_generation,
                request_id=request.id,
                delegation_id=edge.id,
                task_id=child.task_id,
                execution_id=child.execution_id,
                authorization=authorization,
            )
        except Exception:
            db.rollback()
            raise


def validate_running_delegated_child(
    session_factory: sessionmaker[Session],
    *,
    job_id: str,
    owner_id: str,
    worker_token: str,
    job_generation: int,
    claim_token: str,
    claim_generation: int,
    registry: AgentRegistry,
) -> DelegatedChildExecutionAuthorization:
    """Revalidate current child authorization and full lineage at dispatch fences."""
    now = utcnow()
    with session_factory() as db:
        try:
            db.execute(text("BEGIN IMMEDIATE"))
            job = db.scalar(select(BackgroundJob).where(
                BackgroundJob.id == job_id,
                BackgroundJob.owner_id == owner_id,
                BackgroundJob.job_type == "delegated_agent_task_execution",
                BackgroundJob.state == "running",
                BackgroundJob.worker_token == worker_token,
                BackgroundJob.ownership_generation == job_generation,
                BackgroundJob.lease_expires_at > now,
                BackgroundJob.cancellation_requested_at.is_(None),
            ))
            claim = db.get(AgentDelegationJobClaim, job_id)
            if (
                job is None
                or claim is None
                or claim.owner_id != owner_id
                or claim.claim_token != claim_token
                or claim.claim_generation != claim_generation
                or claim.authorized_at is None
                or claim.authorized_at > now
                or claim.authorized_claim_token != claim_token
                or claim.authorized_claim_generation != claim_generation
                or claim.lease_expires_at is None
                or claim.lease_expires_at <= now
            ):
                raise ExecutionFenceLost("Delegated child claim or job ownership is no longer current.")
            request, edge, child = _validate_claim_lineage(
                db, job=job, owner_id=owner_id, registry=registry,
            )
            if (
                claim.request_id != request.id
                or claim.delegation_id != edge.id
                or claim.task_id != child.task_id
                or claim.execution_id != child.execution_id
            ):
                raise ExecutionFenceLost("Delegated child claim lineage changed.")
            decision = SecurityAuthority(db).authorize(
                "agent_runtime",
                resource_summary="delegated_child_dispatch",
                payload={"job_id": job_id, "delegation_id": edge.id},
                allow_daily_policy=False,
            )
            if not decision.allowed:
                raise ExecutionFenceLost("SecurityAuthority denied delegated child dispatch.")
            db.commit()
            categories = json.loads(edge.effective_tool_categories_json)
            if not isinstance(categories, list) or not all(isinstance(item, str) for item in categories):
                raise ExecutionFenceLost("Delegated child tool scope is malformed.")
            return DelegatedChildExecutionAuthorization(
                job_id=job.id,
                owner_id=owner_id,
                request_id=request.id,
                delegation_id=edge.id,
                task_id=child.task_id,
                execution_id=child.execution_id,
                claim_token=claim_token,
                claim_generation=claim_generation,
                authorized_at=claim.authorized_at,
                privacy_ceiling=edge.privacy_ceiling,
                provider_preference=edge.provider_preference,
                allowed_tool_categories=tuple(categories),
                allowed_tool_ids=(),
                context_access=edge.context_access,
            )
        except Exception:
            db.rollback()
            raise
