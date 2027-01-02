from __future__ import annotations

import hashlib
import json
import re
import unicodedata
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from uuid import uuid4

from sqlalchemy import func, select, text, update
from sqlalchemy.orm import Session, sessionmaker

from app.agents.checkpoints import ExecutionCursor, _assert_live_claim, _steps_digest
from app.agents.registry import (
    AgentDefinition,
    AgentExecutionContext,
    AgentRegistry,
    definition_fingerprint,
    intersect_agent_permissions,
)
from app.agents.plan_approval import (
    PlanApprovalError,
    mark_plan_admitted,
    validate_approved_plan_for_admission,
)
from app.core.config import get_settings
from app.jobs.fencing import JobLeaseFence
from app.jobs.service import _event, count_pending_jobs, utcnow
from app.models.entities import (
    AgentDefinitionVersion,
    AgentDelegation,
    AgentDelegationRequest,
    AgentExecution,
    AgentExecutionCheckpoint,
    AgentTask,
    BackgroundJob,
    DailyPolicyLimit,
    SystemControlState,
)
from app.security.authority import SecurityAuthority
from app.security.zones import sanitize_sensitive_text
from app.tools.execution_fence import ExecutionFenceLost

_KEY = re.compile(r"^[A-Za-z0-9._:-]{8,120}$")
_MAX_BATCH = 3
_MAX_CHILDREN_PER_PARENT = 3
_MAX_DESCENDANTS_PER_ROOT = 8
_MAX_ACTIVE_PER_ROOT = 8
_MAX_OBJECTIVE_CHARS = 2000
_MAX_TOTAL_OBJECTIVE_CHARS = 4000
_DAILY_ACTION = "agent_delegate"
_ADMISSION_GENERATION_PINS = {"job": 0, "execution": 0, "task_reservation": 0}


class DelegationAdmissionError(ValueError):
    """A safe rejection of an internal child-admission request."""


@dataclass(frozen=True, slots=True)
class ChildAdmission:
    agent_id: str
    version: int
    objective: str


@dataclass(frozen=True, slots=True)
class AdmittedChild:
    delegation_id: str
    task_id: str
    job_id: str
    execution_id: str


@dataclass(frozen=True, slots=True)
class AdmissionResult:
    request_id: str
    checkpoint: ExecutionCursor
    children: tuple[AdmittedChild, ...]
    replayed: bool = False


def _clean_objective(value: str) -> str:
    normalized = unicodedata.normalize("NFC", value).strip()
    if not normalized or len(normalized) > _MAX_OBJECTIVE_CHARS:
        raise DelegationAdmissionError("Child objective must contain 1-2000 characters.")
    # Child objectives are task data, not credentials or arbitrary dispatch payloads.
    if sanitize_sensitive_text(normalized) != normalized:
        raise DelegationAdmissionError("Child objective contains prohibited credential-like content.")
    return normalized


def _request_hash(children: tuple[ChildAdmission, ...]) -> str:
    body = [
        {"agent_id": item.agent_id, "version": item.version, "objective": _clean_objective(item.objective)}
        for item in children
    ]
    canonical = json.dumps(body, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _begin_immediate(db: Session) -> None:
    db.execute(text("BEGIN IMMEDIATE"))


def _consume_delegation_budget(db: Session, count: int, now: datetime) -> None:
    today = now.astimezone(timezone.utc).date().isoformat()
    policy = db.scalar(select(DailyPolicyLimit).where(DailyPolicyLimit.action_type == _DAILY_ACTION))
    if policy is None or not policy.enabled or policy.max_per_day < count:
        raise DelegationAdmissionError("No sufficient active daily delegation policy is configured.")
    if policy.quota_date != today:
        policy.quota_date = today
        policy.used_today = 0
    if policy.used_today + count > policy.max_per_day:
        raise DelegationAdmissionError("The daily delegation budget is exhausted.")
    policy.used_today += count
    policy.updated_at = now


def _resolve_definition(db: Session, registry: AgentRegistry, agent_id: str, version: int) -> tuple[AgentDefinition, str]:
    definition = registry.resolve(agent_id, version)
    fingerprint = definition_fingerprint(definition)
    pinned = db.get(AgentDefinitionVersion, (agent_id, version))
    if pinned is None or pinned.fingerprint != fingerprint:
        raise DelegationAdmissionError("Agent definition version is not pinned or its fingerprint changed.")
    return definition, fingerprint


def _valid_child_lifecycle(
    edge: AgentDelegation,
    task: AgentTask,
    execution: AgentExecution,
    job: BackgroundJob,
    *,
    generation_pinned: bool,
    checkpoint: AgentExecutionCheckpoint | None,
) -> bool:
    """Accept only a live, coherent child batch while the parent is yielded.

    M1 has no child-job claim path, so persisted edges remain ``admitted``. Running
    and yielded nested-parent records are accepted only when their current
    append-only checkpoint proves execution, job, task, ownership and reservation
    generations. A future edge lifecycle transition must update this contract.
    """
    admitted = (
        edge.status == "admitted"
        and task.status == "planned"
        and execution.status == "admitted"
        and job.state == "queued"
        and task.execution_owner_id is None
        and task.execution_token is None
        and task.execution_generation == _ADMISSION_GENERATION_PINS["task_reservation"]
        and task.execution_lease_expires_at is None
        and execution.ownership_generation == _ADMISSION_GENERATION_PINS["execution"]
        and execution.checkpoint_version == 0
        and execution.started_at is None
        and execution.completed_at is None
        and job.ownership_generation == _ADMISSION_GENERATION_PINS["job"]
        and job.attempt_count == 0
        and job.started_at is None
        and job.worker_token is None
        and job.lease_expires_at is None
        and job.next_retry_at is None
        and job.cancellation_requested_at is None
        and job.completed_at is None
    )
    now = utcnow()
    # Execution is still represented by the admission edge. Worker lifecycle is
    # proven by the child job/task/execution records and their fenced checkpoint.
    running_checkpoint = False
    if checkpoint is not None:
        try:
            steps = json.loads(task.steps_json or "[]")
        except (TypeError, ValueError):
            steps = None
        phase_valid = checkpoint.phase in {"ready", "attempt_started", "dispatching", "step_completed"}
        cursor_valid = (
            type(checkpoint.next_step_index) is int
            and isinstance(steps, list)
            and 0 <= checkpoint.next_step_index <= len(steps)
        )
        if checkpoint.phase == "dispatching":
            active_step_valid = (
                type(checkpoint.active_step_id) is int
                and isinstance(steps, list)
                and checkpoint.next_step_index < len(steps)
                and isinstance(steps[checkpoint.next_step_index], dict)
                and steps[checkpoint.next_step_index].get("id") == checkpoint.active_step_id
            )
        else:
            active_step_valid = checkpoint.active_step_id is None
        running_checkpoint = bool(
            checkpoint.owner_id == edge.owner_id
            and checkpoint.job_id == job.id
            and checkpoint.task_id == task.id
            and checkpoint.execution_id == execution.id
            and checkpoint.version == execution.checkpoint_version
            and checkpoint.ownership_generation == job.ownership_generation == execution.ownership_generation
            and checkpoint.reservation_generation == task.execution_generation
            and phase_valid
            and cursor_valid
            and active_step_valid
            and checkpoint.task_steps_sha256 == _steps_digest(task.steps_json or "[]")
        )
    running = (
        generation_pinned
        and running_checkpoint
        and edge.status == "admitted"
        and task.status == "running"
        and execution.status == "running"
        and job.state == "running"
        and task.execution_owner_id == edge.owner_id
        and bool(task.execution_token)
        and task.execution_generation > 0
        and task.execution_lease_expires_at is not None
        and task.execution_lease_expires_at > now
        and bool(job.worker_token)
        and job.cancellation_requested_at is None
        and job.ownership_generation == execution.ownership_generation
        and job.ownership_generation > _ADMISSION_GENERATION_PINS["job"]
        and job.lease_expires_at is not None
        and job.lease_expires_at > now
        and task.execution_lease_expires_at <= job.lease_expires_at
        and job.attempt_count > 0
        and job.started_at is not None
        and job.next_retry_at is None
        and job.completed_at is None
        and execution.checkpoint_version > 0
        and execution.started_at is not None
        and execution.completed_at is None
    )
    yielded_checkpoint = bool(
        checkpoint is not None
        and checkpoint.owner_id == edge.owner_id
        and checkpoint.job_id == job.id
        and checkpoint.task_id == task.id
        and checkpoint.execution_id == execution.id
        and checkpoint.version == execution.checkpoint_version
        and checkpoint.ownership_generation == job.ownership_generation == execution.ownership_generation
        and checkpoint.reservation_generation == task.execution_generation
        and checkpoint.phase == "waiting_child"
        and isinstance(checkpoint.delegation_request_id, str)
        and bool(checkpoint.delegation_request_id)
        and type(checkpoint.next_step_index) is int
        and isinstance(steps, list)
        and 0 <= checkpoint.next_step_index < len(steps)
        and type(checkpoint.active_step_id) is int
        and isinstance(steps[checkpoint.next_step_index], dict)
        and steps[checkpoint.next_step_index].get("id") == checkpoint.active_step_id
        and checkpoint.task_steps_sha256 == _steps_digest(task.steps_json or "[]")
    ) if checkpoint is not None else False
    waiting_children = (
        generation_pinned
        and yielded_checkpoint
        and edge.status == "admitted"
        and task.status == "waiting_children"
        and task.last_execution_id == execution.id
        and task.execution_owner_id is None
        and task.execution_token is None
        and task.execution_generation > 0
        and task.execution_lease_expires_at is None
        and execution.status == "waiting_children"
        and execution.delegation_depth < 2
        and execution.started_at is not None
        and execution.completed_at is None
        and execution.checkpoint_version > 0
        and job.state == "waiting_children"
        and job.ownership_generation == execution.ownership_generation
        and job.ownership_generation > _ADMISSION_GENERATION_PINS["job"]
        and job.worker_token is None
        and job.lease_expires_at is None
        and job.cancellation_requested_at is None
        and job.attempt_count > 0
        and job.started_at is not None
        and job.next_retry_at is None
        and job.completed_at is None
    )
    terminal_statuses = {
        ("completed", "succeeded", "succeeded"),
        ("failed", "failed", "failed"),
        ("cancelled", "cancelled", "cancelled"),
    }
    cancelled_before_start = (
        generation_pinned
        and edge.status == "admitted"
        and (task.status, execution.status, job.state) == ("cancelled", "cancelled", "cancelled")
        and task.last_execution_id == execution.id
        and task.execution_owner_id is None
        and task.execution_token is None
        and task.execution_generation == _ADMISSION_GENERATION_PINS["task_reservation"]
        and task.execution_lease_expires_at is None
        and execution.ownership_generation == _ADMISSION_GENERATION_PINS["execution"]
        and execution.checkpoint_version == 0
        and execution.started_at is None
        and execution.completed_at is not None
        and checkpoint is None
        and job.ownership_generation == _ADMISSION_GENERATION_PINS["job"]
        and job.attempt_count == 0
        and job.started_at is None
        and job.completed_at is not None
        and job.worker_token is None
        and job.lease_expires_at is None
        and job.next_retry_at is None
        and job.cancellation_requested_at is not None
    )
    terminal = (
        generation_pinned
        and edge.status == "admitted"
        and (task.status, execution.status, job.state) in terminal_statuses
        and task.last_execution_id == execution.id
        and task.execution_owner_id is None
        and task.execution_token is None
        and task.execution_lease_expires_at is None
        and execution.completed_at is not None
        and job.completed_at is not None
        and job.worker_token is None
        and job.lease_expires_at is None
        and job.next_retry_at is None
        and job.attempt_count > 0
        and job.started_at is not None
        and (
            # A planner/security denial before execution start is terminal with
            # no checkpoint and no external operation having been dispatched.
            execution.ownership_generation == 0
            and execution.checkpoint_version == 0
            and execution.started_at is None
            and checkpoint is None
            and task.execution_generation == _ADMISSION_GENERATION_PINS["task_reservation"]
            or
            # Once execution started, the append-only cursor and all three
            # ownership domains must agree. A dispatching phase remains terminal
            # evidence of an uncertain side effect and is never resumed here.
            checkpoint is not None
            and checkpoint.owner_id == edge.owner_id
            and checkpoint.job_id == job.id
            and checkpoint.task_id == task.id
            and checkpoint.execution_id == execution.id
            and checkpoint.version == execution.checkpoint_version
            and checkpoint.ownership_generation == job.ownership_generation == execution.ownership_generation
            and checkpoint.reservation_generation == task.execution_generation
            and checkpoint.phase in {"ready", "attempt_started", "dispatching", "step_completed", "terminal"}
            and checkpoint.task_steps_sha256 == _steps_digest(task.steps_json or "[]")
        )
    )
    return admitted or running or waiting_children or terminal or cancelled_before_start


def _validate_persisted_batch(
    db: Session,
    request: AgentDelegationRequest,
    *,
    registry: AgentRegistry,
    expected_hash: str | None = None,
    expected_parent_owner_id: str | None = None,
    expected_parent_execution_id: str | None = None,
    expected_parent_task_id: str | None = None,
    expected_parent_job_id: str | None = None,
    expected_parent_step_id: int | None = None,
    expected_checkpoint_version: int | None = None,
) -> tuple[AdmittedChild, ...]:
    """Prove an immutable request still has its complete, canonical persisted batch.

    This function is called only while the caller holds the SQLite IMMEDIATE
    transaction. It deliberately rejects inconsistent history instead of repairing it.
    """
    if (
        request.status != "admitted"
        or request.child_count < 1
        or request.child_count > _MAX_BATCH
        or not re.fullmatch(r"[0-9a-f]{64}", request.request_hash or "")
        or (expected_hash is not None and request.request_hash != expected_hash)
        or (expected_parent_owner_id is not None and request.owner_id != expected_parent_owner_id)
        or (expected_parent_execution_id is not None and request.parent_execution_id != expected_parent_execution_id)
        or (expected_parent_task_id is not None and request.parent_task_id != expected_parent_task_id)
        or (expected_parent_job_id is not None and request.parent_job_id != expected_parent_job_id)
        or (expected_parent_step_id is not None and request.parent_step_id != expected_parent_step_id)
        or (expected_checkpoint_version is not None and request.parent_checkpoint_version != expected_checkpoint_version)
    ):
        raise DelegationAdmissionError("Persisted delegation request identity or hash is inconsistent.")

    parent = db.scalar(select(AgentExecution).where(
        AgentExecution.id == request.parent_execution_id,
        AgentExecution.owner_id == request.owner_id,
        AgentExecution.task_id == request.parent_task_id,
        AgentExecution.job_id == request.parent_job_id,
    ))
    parent_task = db.scalar(select(AgentTask).where(
        AgentTask.id == request.parent_task_id,
        AgentTask.owner_id == request.owner_id,
    ))
    parent_job = db.scalar(select(BackgroundJob).where(
        BackgroundJob.id == request.parent_job_id,
        BackgroundJob.owner_id == request.owner_id,
        BackgroundJob.resource_key == request.parent_task_id,
    ))
    if parent is None or parent_task is None or parent_job is None:
        raise DelegationAdmissionError("Persisted delegation request parent references are inconsistent.")
    try:
        parent_definition, parent_fingerprint = _resolve_definition(
            db, registry, parent.agent_id, parent.registry_version,
        )
    except (LookupError, PermissionError) as exc:
        raise DelegationAdmissionError("Persisted delegation parent definition is unavailable.") from exc
    if (
        parent_fingerprint != parent.definition_fingerprint
        or parent.privacy_ceiling not in {"local_only", "cloud_allowed"}
    ):
        raise DelegationAdmissionError("Persisted delegation parent definition fingerprint is inconsistent.")

    root_id = parent.root_execution_id or parent.id
    root = db.scalar(select(AgentExecution).where(
        AgentExecution.id == root_id,
        AgentExecution.owner_id == request.owner_id,
        AgentExecution.root_execution_id == root_id,
        AgentExecution.delegation_depth == 0,
    ))
    checkpoint_version = request.parent_checkpoint_version + 1
    yield_checkpoint = db.scalar(select(AgentExecutionCheckpoint).where(
        AgentExecutionCheckpoint.owner_id == request.owner_id,
        AgentExecutionCheckpoint.execution_id == parent.id,
        AgentExecutionCheckpoint.task_id == parent.task_id,
        AgentExecutionCheckpoint.job_id == parent.job_id,
        AgentExecutionCheckpoint.version == checkpoint_version,
    ))
    if (
        root is None
        or parent.root_execution_id != root_id
        or parent.status != "waiting_children"
        or parent.checkpoint_version != checkpoint_version
        or parent_task.last_execution_id != parent.id
        or parent_task.status != "waiting_children"
        or parent_job.state != "waiting_children"
        or yield_checkpoint is None
        or yield_checkpoint.phase != "waiting_child"
        or yield_checkpoint.delegation_request_id != request.id
        or yield_checkpoint.ownership_generation != parent.ownership_generation
        or yield_checkpoint.ownership_generation != parent_job.ownership_generation
        or yield_checkpoint.reservation_generation != parent_task.execution_generation
    ):
        raise DelegationAdmissionError("Persisted delegation request has no consistent yielded parent checkpoint.")

    edges = list(db.scalars(select(AgentDelegation).where(
        AgentDelegation.request_id == request.id,
    ).order_by(AgentDelegation.child_ordinal)).all())
    if len(edges) != request.child_count or [edge.child_ordinal for edge in edges] != list(range(request.child_count)):
        raise DelegationAdmissionError("Persisted delegation batch is incomplete or has invalid ordering.")
    try:
        manifest = json.loads(request.child_manifest_json) if request.child_manifest_json is not None else None
    except (TypeError, ValueError) as exc:
        raise DelegationAdmissionError("Persisted delegation child identity manifest is malformed.") from exc
    identity_manifest = [
        {
            "ordinal": edge.child_ordinal,
            "delegation_id": edge.id,
            "task_id": edge.child_task_id,
            "job_id": edge.child_job_id,
            "execution_id": edge.child_execution_id,
        }
        for edge in edges
    ]
    pinned_manifest = [
        {**item, "admission_generations": _ADMISSION_GENERATION_PINS}
        for item in identity_manifest
    ]
    pins_are_well_typed = (
        isinstance(manifest, list)
        and len(manifest) == len(pinned_manifest)
        and all(
            isinstance(item, dict)
            and isinstance(item.get("admission_generations"), dict)
            and set(item["admission_generations"]) == set(_ADMISSION_GENERATION_PINS)
            and all(
                type(item["admission_generations"][key]) is int
                for key in _ADMISSION_GENERATION_PINS
            )
            for item in manifest
        )
    )
    generation_pinned = pins_are_well_typed and manifest == pinned_manifest
    # M1.5 manifests predate generation pins. They remain usable only for the
    # original unclaimed generation-zero state; the lifecycle check below rejects
    # any advanced generation paired with this legacy manifest.
    legacy_manifest = manifest == identity_manifest
    if not generation_pinned and not legacy_manifest:
        raise DelegationAdmissionError("Persisted delegation child identities do not match the immutable manifest.")

    canonical_children: list[ChildAdmission] = []
    admitted: list[AdmittedChild] = []
    seen_ids: set[str] = set()
    for edge in edges:
        child_task = db.scalar(select(AgentTask).where(
            AgentTask.id == edge.child_task_id,
            AgentTask.owner_id == request.owner_id,
        ))
        child_execution = db.scalar(select(AgentExecution).where(
            AgentExecution.id == edge.child_execution_id,
            AgentExecution.owner_id == request.owner_id,
        ))
        child_job = db.scalar(select(BackgroundJob).where(
            BackgroundJob.id == edge.child_job_id,
            BackgroundJob.owner_id == request.owner_id,
        ))
        if child_task is None or child_execution is None or child_job is None:
            raise DelegationAdmissionError("Persisted delegation batch has missing or cross-owner child records.")

        child_checkpoint = None
        if child_execution.status in {"running", "waiting_children", "succeeded", "failed", "cancelled"}:
            checkpoint_rows = list(db.scalars(
                select(AgentExecutionCheckpoint)
                .where(AgentExecutionCheckpoint.execution_id == child_execution.id)
                .order_by(AgentExecutionCheckpoint.version.desc())
                .limit(2)
            ).all())
            current_checkpoint_count = db.scalar(select(func.count()).select_from(
                AgentExecutionCheckpoint
            ).where(
                AgentExecutionCheckpoint.execution_id == child_execution.id,
                AgentExecutionCheckpoint.version == child_execution.checkpoint_version,
            ))
            if (
                checkpoint_rows
                and checkpoint_rows[0].version == child_execution.checkpoint_version
                and current_checkpoint_count == 1
            ):
                child_checkpoint = checkpoint_rows[0]

        try:
            definition, fingerprint = _resolve_definition(db, registry, edge.child_agent_id, edge.definition_version)
        except (LookupError, PermissionError) as exc:
            raise DelegationAdmissionError("Persisted delegation child definition is unavailable.") from exc
        permissions = intersect_agent_permissions(
            parent_definition.capabilities,
            parent_definition.provider_preference,
            definition,
            parent.privacy_ceiling,
        )
        try:
            categories = json.loads(edge.effective_tool_categories_json)
            tool_ids = json.loads(edge.effective_tool_ids_json)
        except (TypeError, ValueError) as exc:
            raise DelegationAdmissionError("Persisted delegation permission ceiling is malformed.") from exc
        expected_provider = (
            "local"
            if parent.privacy_ceiling == "local_only"
            or parent_definition.provider_preference == "local"
            or definition.provider_preference == "local"
            else permissions.provider_preference
        )
        expected_input = json.dumps({"task_id": edge.child_task_id, "approval_ids": []}, separators=(",", ":"))
        if (
            edge.owner_id != request.owner_id
            or edge.parent_execution_id != parent.id
            or edge.parent_task_id != parent.task_id
            or edge.parent_step_id != request.parent_step_id
            or edge.parent_checkpoint_version != checkpoint_version
            or edge.root_execution_id != root_id
            or edge.depth != parent.delegation_depth + 1
            or edge.child_agent_id != definition.agent_id
            or edge.child_agent_id not in parent_definition.allowed_child_agent_ids
            or edge.definition_fingerprint != fingerprint
            or edge.privacy_ceiling != permissions.privacy_ceiling
            or edge.provider_preference != expected_provider
            or not isinstance(categories, list)
            or not all(isinstance(category, str) for category in categories)
            or categories != sorted(set(categories))
            or not set(categories).issubset(permissions.allowed_tool_categories)
            or not isinstance(tool_ids, list)
            or tool_ids != []
            or edge.context_access != "none"
            or edge.context_grant_id is not None
            or edge.id in seen_ids
            or edge.child_task_id in seen_ids
            or edge.child_job_id in seen_ids
            or edge.child_execution_id in seen_ids
            or child_task.agent_id != edge.child_agent_id
            or child_task.registry_version != edge.definition_version
            or child_task.definition_fingerprint != edge.definition_fingerprint
            or child_task.privacy_ceiling != edge.privacy_ceiling
            or child_task.last_execution_id != child_execution.id
            or child_execution.task_id != child_task.id
            or child_execution.job_id != child_job.id
            or child_execution.parent_execution_id != parent.id
            or child_execution.root_execution_id != root_id
            or child_execution.delegation_depth != edge.depth
            or child_execution.agent_id != edge.child_agent_id
            or child_execution.registry_version != edge.definition_version
            or child_execution.definition_fingerprint != edge.definition_fingerprint
            or child_execution.privacy_ceiling != edge.privacy_ceiling
            or child_job.resource_key != child_task.id
            or child_job.job_type != "delegated_agent_task_execution"
            or child_job.idempotency_key != f"delegation:{request.id}:{edge.child_ordinal}"
            or child_job.input_json != expected_input
            or not _valid_child_lifecycle(
                edge, child_task, child_execution, child_job,
                generation_pinned=generation_pinned, checkpoint=child_checkpoint,
            )
        ):
            raise DelegationAdmissionError("Persisted delegation child identity or provenance is inconsistent.")

        if child_execution.status == "waiting_children":
            if child_checkpoint is None:
                raise DelegationAdmissionError("Yielded nested child has no current checkpoint.")
            nested_request = db.get(AgentDelegationRequest, child_checkpoint.delegation_request_id)
            if (
                nested_request is None
                or nested_request.id == request.id
                or nested_request.owner_id != child_execution.owner_id
                or nested_request.parent_execution_id != child_execution.id
                or nested_request.parent_task_id != child_task.id
                or nested_request.parent_job_id != child_job.id
                or nested_request.parent_checkpoint_version + 1 != child_checkpoint.version
                or nested_request.status != "admitted"
            ):
                raise DelegationAdmissionError("Yielded nested child request identity is inconsistent.")
            _validate_persisted_batch(db, nested_request, registry=registry)

        # The request digest's canonical payload is precisely this ordered tuple.
        canonical_children.append(ChildAdmission(edge.child_agent_id, edge.definition_version, child_task.objective))
        admitted.append(AdmittedChild(edge.id, child_task.id, child_job.id, child_execution.id))
        seen_ids.update((edge.id, child_task.id, child_job.id, child_execution.id))

    if _request_hash(tuple(canonical_children)) != request.request_hash:
        raise DelegationAdmissionError("Persisted delegation child content does not match its immutable request hash.")
    return tuple(admitted)


def _assert_persisted_parent_lineage(
    db: Session, parent: AgentExecution, *, root_id: str, registry: AgentRegistry,
) -> None:
    """Prove a nested execution through its unique persisted admission edge."""
    if parent.parent_execution_id is None:
        if parent.id != root_id or parent.root_execution_id != parent.id or parent.delegation_depth != 0:
            raise DelegationAdmissionError("Root execution identity is inconsistent.")
        return

    ancestor = db.scalar(select(AgentExecution).where(
        AgentExecution.id == parent.parent_execution_id,
        AgentExecution.owner_id == parent.owner_id,
    ))
    if (
        ancestor is None
        or parent.root_execution_id != root_id
        or ancestor.root_execution_id != root_id
        or ancestor.delegation_depth + 1 != parent.delegation_depth
    ):
        raise DelegationAdmissionError("Nested parent ancestry does not match its persisted root.")

    # Query without owner filtering first so a cross-owner edge or duplicate
    # lineage is rejected as ambiguous instead of being hidden by the scope.
    edges = list(db.scalars(select(AgentDelegation).where(
        AgentDelegation.child_execution_id == parent.id,
    )).all())
    if len(edges) != 1:
        raise DelegationAdmissionError("Nested parent must have exactly one canonical delegation edge.")
    edge = edges[0]
    request = db.get(AgentDelegationRequest, edge.request_id)
    if request is None:
        raise DelegationAdmissionError("Nested parent delegation request is missing.")
    _validate_persisted_batch(db, request, registry=registry)
    yield_checkpoint = db.scalar(select(AgentExecutionCheckpoint).where(
        AgentExecutionCheckpoint.execution_id == ancestor.id,
        AgentExecutionCheckpoint.owner_id == parent.owner_id,
        AgentExecutionCheckpoint.job_id == ancestor.job_id,
        AgentExecutionCheckpoint.task_id == ancestor.task_id,
        AgentExecutionCheckpoint.version == edge.parent_checkpoint_version,
    ))
    ancestor_task = db.scalar(select(AgentTask).where(
        AgentTask.id == ancestor.task_id,
        AgentTask.owner_id == parent.owner_id,
    ))
    ancestor_job = db.scalar(select(BackgroundJob).where(
        BackgroundJob.id == ancestor.job_id,
        BackgroundJob.owner_id == parent.owner_id,
        BackgroundJob.resource_key == ancestor.task_id,
        BackgroundJob.state == "waiting_children",
    )) if ancestor.job_id else None
    if (
        ancestor_task is None
        or ancestor_job is None
        or yield_checkpoint is None
        or edge.owner_id != parent.owner_id
        or edge.parent_execution_id != ancestor.id
        or edge.child_execution_id != parent.id
        or edge.root_execution_id != root_id
        or edge.parent_task_id != ancestor.task_id
        or edge.child_task_id != parent.task_id
        or edge.child_job_id != parent.job_id
        or edge.child_agent_id != parent.agent_id
        or edge.definition_version != parent.registry_version
        or edge.definition_fingerprint != parent.definition_fingerprint
        or edge.depth != parent.delegation_depth
        or edge.privacy_ceiling != parent.privacy_ceiling
        or request.owner_id != parent.owner_id
        or request.parent_execution_id != ancestor.id
        or request.parent_task_id != ancestor.task_id
        or request.parent_job_id != ancestor.job_id
        or request.parent_step_id != edge.parent_step_id
        or request.parent_checkpoint_version + 1 != edge.parent_checkpoint_version
        or request.child_count <= edge.child_ordinal
        or request.status != "admitted"
        or yield_checkpoint.phase != "waiting_child"
        or yield_checkpoint.delegation_request_id != request.id
        or yield_checkpoint.ownership_generation != ancestor.ownership_generation
        or yield_checkpoint.ownership_generation != ancestor_job.ownership_generation
        or yield_checkpoint.reservation_generation != ancestor_task.execution_generation
        or ancestor.status != "waiting_children"
        or ancestor.checkpoint_version != edge.parent_checkpoint_version
        or ancestor_task.status != "waiting_children"
        or ancestor_task.last_execution_id != ancestor.id
    ):
        raise DelegationAdmissionError("Nested parent delegation edge or suspended ancestor is inconsistent.")


def admit_children(
    session_factory: sessionmaker[Session],
    *,
    parent_context: AgentExecutionContext,
    parent_reservation,
    parent_fence: JobLeaseFence,
    parent_step_id: int,
    expected_checkpoint_version: int,
    request_key: str,
    children: tuple[ChildAdmission, ...],
    registry: AgentRegistry,
    plan_approval_id: str | None = None,
    plan_fingerprint: str | None = None,
) -> AdmissionResult:
    """Atomically persist an internal child batch and yield its live parent.

    No API accepts parent or owner identifiers. They are derived from the server-held
    execution context and current job fence. The queued child job type remains excluded
    from all worker handlers until a later approved milestone.
    """
    if not _KEY.fullmatch(request_key):
        raise DelegationAdmissionError("Delegation request key must be 8-120 safe ASCII characters.")
    if not 1 <= len(children) <= _MAX_BATCH:
        raise DelegationAdmissionError("A delegation batch must contain 1-3 children.")
    if parent_context.owner_id != parent_fence.owner_id:
        raise DelegationAdmissionError("Parent owner and job owner do not match.")
    if parent_context.execution_id == "" or parent_context.task_id == "":
        raise DelegationAdmissionError("Parent execution identity is incomplete.")
    if parent_context.context_access != "none":
        raise DelegationAdmissionError("M1 does not permit delegated context sharing.")
    if (plan_approval_id is None) != (plan_fingerprint is None):
        raise DelegationAdmissionError("Approved plan identity is incomplete.")
    if parent_context.privacy_ceiling not in {"local_only", "cloud_allowed"}:
        raise DelegationAdmissionError("Parent privacy ceiling is missing or invalid.")
    if len({item.agent_id for item in children}) != len(children):
        raise DelegationAdmissionError("A child agent may appear only once in a batch.")
    clean_children = tuple(ChildAdmission(item.agent_id, item.version, _clean_objective(item.objective)) for item in children)
    total_chars = sum(len(item.objective) for item in clean_children)
    if total_chars > _MAX_TOTAL_OBJECTIVE_CHARS:
        raise DelegationAdmissionError("Combined child objective size exceeds the admission limit.")
    digest = _request_hash(clean_children)
    now = utcnow()

    with session_factory() as db:
        try:
            _begin_immediate(db)
            # Resolve idempotent retries first. They do not re-yield a parent or charge quota.
            prior = db.scalar(select(AgentDelegationRequest).where(
                AgentDelegationRequest.owner_id == parent_context.owner_id,
                AgentDelegationRequest.parent_execution_id == parent_context.execution_id,
                AgentDelegationRequest.parent_step_id == parent_step_id,
                AgentDelegationRequest.request_key == request_key,
            ))
            if prior is not None:
                if prior.request_hash != digest:
                    raise DelegationAdmissionError("Delegation idempotency key was reused with different content.")
                rows = _validate_persisted_batch(
                    db,
                    prior,
                    registry=registry,
                    expected_hash=digest,
                    expected_parent_owner_id=parent_context.owner_id,
                    expected_parent_execution_id=parent_context.execution_id,
                    expected_parent_task_id=parent_context.task_id,
                    expected_parent_job_id=parent_fence.job_id,
                    expected_parent_step_id=parent_step_id,
                    expected_checkpoint_version=expected_checkpoint_version,
                )
                replay_parent = db.scalar(select(AgentExecution).where(
                    AgentExecution.id == prior.parent_execution_id,
                    AgentExecution.owner_id == prior.owner_id,
                ))
                if replay_parent is None:
                    raise DelegationAdmissionError("Persisted replay parent identity is unavailable.")
                if plan_approval_id is not None and plan_fingerprint is not None:
                    try:
                        plan_task = db.get(AgentTask, parent_context.task_id)
                        if plan_task is None:
                            raise PlanApprovalError("Approved plan root task is unavailable.")
                        snapshot = validate_approved_plan_for_admission(
                            db,
                            task=plan_task,
                            owner_id=parent_context.owner_id,
                            approval_id=plan_approval_id,
                            plan_fingerprint=plan_fingerprint,
                            expected_request_id=prior.id,
                            registry=registry,
                        )
                        if tuple(
                            ChildAdmission(agent_id, version, objective)
                            for agent_id, version, objective in snapshot.children
                        ) != clean_children:
                            raise PlanApprovalError("Replay children differ from the approved plan.")
                    except PlanApprovalError as exc:
                        raise DelegationAdmissionError("Approved plan replay is no longer valid.") from exc
                elif plan_approval_id is not None or plan_fingerprint is not None:
                    raise DelegationAdmissionError("Approved plan identity is incomplete.")
                _assert_persisted_parent_lineage(
                    db,
                    replay_parent,
                    root_id=replay_parent.root_execution_id or replay_parent.id,
                    registry=registry,
                )
                return AdmissionResult(
                    prior.id,
                    ExecutionCursor(parent_context.execution_id, prior.parent_checkpoint_version + 1, 0, "waiting_child"),
                    rows,
                    True,
                )

            if parent_fence.lost.is_set():
                raise ExecutionFenceLost("Parent worker ownership is already uncertain.")

            state = db.get(SystemControlState, "global")
            if state is None or state.mode != "active":
                raise DelegationAdmissionError("Emergency Stop is active or security state is unavailable.")
            decision = SecurityAuthority(db).authorize(
                "agent_runtime",
                resource_summary="agent_child_admission",
                payload={"child_count": len(clean_children)},
                allow_daily_policy=False,
            )
            if not decision.allowed:
                raise DelegationAdmissionError("SecurityAuthority denied child admission.")
            parent_task = _assert_live_claim(
                db, task_id=parent_context.task_id, owner_id=parent_context.owner_id,
                reservation=parent_reservation, fence=parent_fence, now=now,
            )
            if parent_task.last_execution_id != parent_context.execution_id:
                raise ExecutionFenceLost("Task no longer points to the requesting parent execution.")
            parent = db.scalar(select(AgentExecution).where(
                AgentExecution.id == parent_context.execution_id,
                AgentExecution.owner_id == parent_context.owner_id,
                AgentExecution.task_id == parent_context.task_id,
                AgentExecution.job_id == parent_fence.job_id,
                AgentExecution.status == "running",
                AgentExecution.ownership_generation == parent_fence.generation,
                AgentExecution.checkpoint_version == expected_checkpoint_version,
            ))
            if parent is None:
                raise ExecutionFenceLost("Parent execution checkpoint or ownership changed.")
            if plan_approval_id is not None and plan_fingerprint is not None:
                try:
                    plan_task = db.get(AgentTask, parent.task_id)
                    if plan_task is None:
                        raise PlanApprovalError("Approved plan root task is unavailable.")
                    snapshot = validate_approved_plan_for_admission(
                        db,
                        task=plan_task,
                        owner_id=parent.owner_id,
                        approval_id=plan_approval_id,
                        plan_fingerprint=plan_fingerprint,
                        expected_request_id=None,
                        registry=registry,
                    )
                    expected_children = tuple(
                        ChildAdmission(agent_id, version, objective)
                        for agent_id, version, objective in snapshot.children
                    )
                    if expected_children != clean_children:
                        raise PlanApprovalError("Admission children differ from the approved plan.")
                except PlanApprovalError as exc:
                    raise DelegationAdmissionError("Approved plan is stale or inconsistent.") from exc
            if (
                parent_task.agent_id != parent.agent_id
                or parent_task.registry_version != parent.registry_version
                or parent_task.definition_fingerprint != parent.definition_fingerprint
                or parent_task.privacy_ceiling != parent.privacy_ceiling
            ):
                raise DelegationAdmissionError("Parent task and logical execution identity do not match.")
            parent_definition, parent_fingerprint = _resolve_definition(
                db, registry, parent.agent_id, parent.registry_version
            )
            if (
                parent_fingerprint != parent.definition_fingerprint
                or parent.agent_id != parent_context.agent_id
                or parent.registry_version != parent_context.registry_version
                or parent_fingerprint != parent_context.definition_fingerprint
                or parent.privacy_ceiling != parent_context.privacy_ceiling
                or parent.parent_execution_id != parent_context.parent_execution_id
                or parent_context.provider_preference != parent_definition.provider_preference
                or not parent_context.allowed_tool_categories.issubset(parent_definition.allowed_tool_categories)
                or parent_definition.delegation_policy_version != 1
            ):
                raise DelegationAdmissionError("Parent agent is not pinned to an enabled delegation policy.")
            latest = db.scalar(select(AgentExecutionCheckpoint).where(
                AgentExecutionCheckpoint.execution_id == parent.id,
                AgentExecutionCheckpoint.owner_id == parent.owner_id,
                AgentExecutionCheckpoint.version == expected_checkpoint_version,
            ))
            if (
                latest is None
                or latest.job_id != parent_fence.job_id
                or latest.task_id != parent_task.id
                or latest.phase not in {"ready", "attempt_started", "step_completed"}
                or latest.ownership_generation != parent_fence.generation
                or latest.reservation_generation != parent_reservation.generation
                or latest.task_steps_sha256 != _steps_digest(parent_task.steps_json or "[]")
            ):
                raise ExecutionFenceLost("Parent checkpoint is unavailable or has uncertain side effects.")
            try:
                parent_steps = json.loads(parent_task.steps_json or "[]")
            except (TypeError, ValueError) as exc:
                raise ExecutionFenceLost("Parent task steps are malformed.") from exc
            if (
                not isinstance(parent_steps, list)
                or parent_step_id < 0
                or parent_step_id >= len(parent_steps)
                or not isinstance(parent_steps[parent_step_id], dict)
                or type(parent_steps[parent_step_id].get("id")) is not int
                or latest.next_step_index != parent_step_id
            ):
                raise DelegationAdmissionError("Delegation step does not match the current parent checkpoint.")
            if parent.delegation_depth >= 2:
                raise DelegationAdmissionError("Maximum delegation depth has been reached.")
            parent_edges = int(db.scalar(select(func.count()).select_from(AgentDelegation).where(
                AgentDelegation.parent_execution_id == parent.id
            )) or 0)
            if parent_edges + len(clean_children) > _MAX_CHILDREN_PER_PARENT:
                raise DelegationAdmissionError("Parent child limit would be exceeded.")
            root_id = parent.root_execution_id or parent.id
            root = db.scalar(select(AgentExecution).where(
                AgentExecution.id == root_id,
                AgentExecution.owner_id == parent.owner_id,
                AgentExecution.root_execution_id == root_id,
                AgentExecution.delegation_depth == 0,
            ))
            if root is None:
                raise DelegationAdmissionError("Parent root lineage cannot be proven safely.")
            _assert_persisted_parent_lineage(db, parent, root_id=root_id, registry=registry)
            descendant_count = int(db.scalar(select(func.count()).select_from(AgentDelegation).where(
                AgentDelegation.root_execution_id == root_id
            )) or 0)
            if descendant_count + len(clean_children) > _MAX_DESCENDANTS_PER_ROOT:
                raise DelegationAdmissionError("Root descendant limit would be exceeded.")
            active_root_jobs = int(db.scalar(select(func.count()).select_from(BackgroundJob).join(
                AgentDelegation, AgentDelegation.child_job_id == BackgroundJob.id
            ).where(
                AgentDelegation.root_execution_id == root_id,
                BackgroundJob.state.in_(("queued", "running", "retry_wait", "waiting_children")),
            )) or 0)
            if active_root_jobs + len(clean_children) + 1 > _MAX_ACTIVE_PER_ROOT:
                raise DelegationAdmissionError("Root active-job limit would be exceeded.")
            # Match JobService's owner-wide capacity states. The fenced parent is
            # currently running and is atomically moved out of that set below.
            pending_after_yield = count_pending_jobs(db, parent.owner_id) - 1 + len(clean_children)
            if pending_after_yield > get_settings().job_max_pending:
                raise DelegationAdmissionError("The owner job queue is full.")

            resolved: list[tuple[ChildAdmission, AgentDefinition, str, frozenset[str], str, str]] = []
            for child in clean_children:
                definition, fingerprint = _resolve_definition(db, registry, child.agent_id, child.version)
                if child.agent_id not in parent_definition.allowed_child_agent_ids:
                    raise DelegationAdmissionError("Parent agent does not allow this child agent.")
                permissions = intersect_agent_permissions(
                    parent_definition.capabilities, parent_definition.provider_preference,
                    definition, parent.privacy_ceiling,
                )
                effective_categories = permissions.allowed_tool_categories.intersection(
                    parent_context.allowed_tool_categories
                )
                effective_provider = (
                    "local"
                    if parent_context.privacy_ceiling == "local_only"
                    or parent_context.provider_preference == "local"
                    or definition.provider_preference == "local"
                    else permissions.provider_preference
                )
                if not permissions.capabilities.issubset(parent_definition.capabilities):
                    raise DelegationAdmissionError("Child capability set exceeds parent authority.")
                if permissions.privacy_ceiling == "cloud_allowed" and parent.privacy_ceiling != "cloud_allowed":
                    raise DelegationAdmissionError("Child privacy ceiling would widen parent privacy.")
                resolved.append((child, definition, fingerprint, effective_categories, permissions.privacy_ceiling, effective_provider))

            _consume_delegation_budget(db, len(clean_children), now)
            request_id = str(uuid4())
            next_version = expected_checkpoint_version + 1
            child_identity_manifest = [
                {
                    "ordinal": ordinal,
                    "delegation_id": str(uuid4()),
                    "task_id": str(uuid4()),
                    "job_id": str(uuid4()),
                    "execution_id": str(uuid4()),
                    "admission_generations": dict(_ADMISSION_GENERATION_PINS),
                }
                for ordinal in range(len(resolved))
            ]
            request = AgentDelegationRequest(
                id=request_id, owner_id=parent.owner_id, parent_execution_id=parent.id,
                parent_task_id=parent.task_id, parent_job_id=parent.job_id or parent_fence.job_id,
                parent_step_id=parent_step_id, parent_checkpoint_version=expected_checkpoint_version,
                request_key=request_key, request_hash=digest, child_count=len(clean_children), status="admitted",
                child_manifest_json=json.dumps(child_identity_manifest, sort_keys=True, separators=(",", ":")),
                created_at=now,
            )
            db.add(request)
            db.flush()
            if plan_approval_id is not None and plan_fingerprint is not None:
                mark_plan_admitted(
                    db,
                    approval_id=plan_approval_id,
                    owner_id=parent.owner_id,
                    plan_fingerprint=plan_fingerprint,
                    request_id=request_id,
                )
            admitted: list[AdmittedChild] = []
            for ordinal, ((child, definition, fingerprint, categories, privacy, provider_preference), identity) in enumerate(
                zip(resolved, child_identity_manifest, strict=True)
            ):
                task_id = identity["task_id"]
                job_id = identity["job_id"]
                execution_id = identity["execution_id"]
                edge_id = identity["delegation_id"]
                task = AgentTask(
                    id=task_id, owner_id=parent.owner_id, agent_id=definition.agent_id,
                    registry_version=definition.version, definition_fingerprint=fingerprint,
                    privacy_ceiling=privacy, objective=child.objective, status="planned", steps_json="[]",
                    result_summary="", requires_approval=False,
                )
                job = BackgroundJob(
                    id=job_id, owner_id=parent.owner_id, job_type="delegated_agent_task_execution",
                    resource_key=task_id, input_json=json.dumps({"task_id": task_id, "approval_ids": []}, separators=(",", ":")),
                    state="queued", scheduled_at=now, attempt_count=0, max_attempts=1, retry_safe=False,
                    idempotency_key=f"delegation:{request_id}:{ordinal}",
                )
                execution = AgentExecution(
                    id=execution_id, owner_id=parent.owner_id, agent_id=definition.agent_id,
                    registry_version=definition.version, definition_fingerprint=fingerprint,
                    privacy_ceiling=privacy, parent_execution_id=parent.id, root_execution_id=root_id,
                    delegation_depth=parent.delegation_depth + 1, task_id=task_id, job_id=job_id,
                    status="admitted", checkpoint_version=0, ownership_generation=0,
                )
                task.last_execution_id = execution_id
                edge = AgentDelegation(
                    id=edge_id, owner_id=parent.owner_id, request_id=request_id, child_ordinal=ordinal,
                    root_execution_id=root_id, parent_execution_id=parent.id, parent_task_id=parent.task_id,
                    parent_step_id=parent_step_id, parent_checkpoint_version=next_version,
                    child_task_id=task_id, child_job_id=job_id, child_execution_id=execution_id,
                    child_agent_id=definition.agent_id, definition_version=definition.version,
                    definition_fingerprint=fingerprint, depth=parent.delegation_depth + 1,
                    effective_tool_categories_json=json.dumps(sorted(categories)),
                    effective_tool_ids_json="[]", provider_preference=provider_preference,
                    privacy_ceiling=privacy, context_access="none", status="admitted", created_at=now,
                )
                db.add_all([task, execution, job])
                db.flush()
                db.add(edge)
                _event(db, job, "delegated_child_admitted", "Child is persisted but not dispatchable in this milestone.")
                admitted.append(AdmittedChild(edge_id, task_id, job_id, execution_id))

            db.flush()
            db.add(AgentExecutionCheckpoint(
                owner_id=parent.owner_id, job_id=parent_fence.job_id, task_id=parent.task_id,
                execution_id=parent.id, version=next_version, ownership_generation=parent_fence.generation,
                reservation_generation=parent_reservation.generation, phase="waiting_child",
                next_step_index=latest.next_step_index,
                active_step_id=int(parent_steps[parent_step_id]["id"]),
                task_steps_sha256=_steps_digest(parent_task.steps_json or "[]"),
                delegation_request_id=request_id, created_at=now,
            ))
            # The actual state writes occur last, after all bounded child rows exist.
            parent_changed = db.execute(update(AgentExecution).where(
                AgentExecution.id == parent.id, AgentExecution.owner_id == parent.owner_id,
                AgentExecution.status == "running", AgentExecution.ownership_generation == parent_fence.generation,
                AgentExecution.checkpoint_version == expected_checkpoint_version,
            ).values(status="waiting_children", checkpoint_version=next_version))
            task_changed = db.execute(update(AgentTask).where(
                AgentTask.id == parent_task.id, AgentTask.owner_id == parent.owner_id,
                AgentTask.status == "running", AgentTask.last_execution_id == parent.id,
                AgentTask.execution_owner_id == parent_reservation.owner_id,
                AgentTask.execution_token == parent_reservation.token,
                AgentTask.execution_generation == parent_reservation.generation,
                AgentTask.execution_lease_expires_at > now,
            ).values(status="waiting_children", execution_owner_id=None, execution_token=None,
                     execution_lease_expires_at=None, updated_at=now))
            job_changed = db.execute(update(BackgroundJob).where(
                BackgroundJob.id == parent_fence.job_id, BackgroundJob.owner_id == parent.owner_id,
                BackgroundJob.state == "running", BackgroundJob.worker_token == parent_fence.worker_token,
                BackgroundJob.ownership_generation == parent_fence.generation,
                BackgroundJob.lease_expires_at > now, BackgroundJob.cancellation_requested_at.is_(None),
            ).values(state="waiting_children", worker_token=None, lease_expires_at=None, updated_at=now))
            if parent_changed.rowcount != 1 or task_changed.rowcount != 1 or job_changed.rowcount != 1:
                raise ExecutionFenceLost("Parent yield lost its ownership compare-and-set.")
            parent_fence.mark_lost("parent_yielded")
            _event(db, db.get(BackgroundJob, parent_fence.job_id), "waiting_children", "Parent yielded to a bounded child batch.")
            db.commit()
            return AdmissionResult(request_id, ExecutionCursor(parent.id, next_version, latest.next_step_index, "waiting_child"), tuple(admitted))
        except Exception:
            db.rollback()
            raise
