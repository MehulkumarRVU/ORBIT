from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from datetime import timedelta
from uuid import uuid4

from sqlalchemy import func, select, text, update
from sqlalchemy.orm import Session, sessionmaker

from app.agents.delegation import (
    DelegationAdmissionError,
    _request_hash,
    _steps_digest,
    _validate_persisted_batch,
)
from app.agents.registry import AgentRegistry, intersect_agent_permissions
from app.agents.checkpoints import ExecutionCursor, _assert_live_claim
from app.agents.plan_execution import (
    PlanExecutionError,
    record_plan_root_outcome,
    validate_plan_request,
)
from app.jobs.service import _event, count_pending_jobs, utcnow
from app.models.entities import (
    AgentDelegation,
    AgentDelegationRequest,
    AgentExecution,
    AgentExecutionCheckpoint,
    AgentParentResume,
    AgentTask,
    BackgroundJob,
    SystemControlState,
)
from app.security.authority import SecurityAuthority
from app.tools.execution_fence import ExecutionFenceLost


_MAX_RESULT_CHARS = 4000
_MAX_DIRECT_CHILDREN = 3
_MAX_ROOT_DESCENDANTS = 8


@dataclass(frozen=True, slots=True)
class ParentResumeAuthorization:
    resume_id: str
    request_id: str
    owner_id: str
    parent_execution_id: str
    parent_task_id: str
    parent_job_id: str
    yield_checkpoint_version: int
    worker_generation: int
    result_digest: str


def _assert_live_parent_resume(
    db: Session, *, resume: AgentParentResume, owner_id: str, job_id: str,
    worker_token: str, job_generation: int, registry: AgentRegistry,
) -> tuple[BackgroundJob, AgentTask, AgentExecution]:
    now = utcnow()
    job = db.scalar(select(BackgroundJob).where(
        BackgroundJob.id == job_id,
        BackgroundJob.owner_id == owner_id,
        BackgroundJob.job_type == "agent_task_execution",
        BackgroundJob.state == "running",
        BackgroundJob.worker_token == worker_token,
        BackgroundJob.ownership_generation == job_generation,
        BackgroundJob.lease_expires_at > now,
        BackgroundJob.cancellation_requested_at.is_(None),
    ))
    task = db.get(AgentTask, resume.parent_task_id)
    execution = db.get(AgentExecution, resume.parent_execution_id)
    if (
        job is None or task is None or execution is None
        or resume.owner_id != owner_id
        or resume.parent_job_id != job_id
        or resume.worker_generation != job_generation
        or resume.state != "running"
        or task.owner_id != owner_id
        or task.last_execution_id != execution.id
        or task.id != resume.parent_task_id
        or task.status not in {"waiting_children", "planned", "running"}
        or execution.owner_id != owner_id
        or execution.task_id != task.id
        or execution.job_id != job_id
        or execution.parent_execution_id is not None
        or execution.root_execution_id != execution.id
        or execution.delegation_depth != 0
    ):
        raise DelegationAdmissionError("Current parent resume job, owner, or execution fence is invalid.")
    if resume.resume_checkpoint_version is None:
        if execution.status != "waiting_children" or execution.checkpoint_version != resume.yield_checkpoint_version:
            raise DelegationAdmissionError("Uncommitted parent resume has advanced or stale execution state.")
    else:
        checkpoint = db.scalar(select(AgentExecutionCheckpoint).where(
            AgentExecutionCheckpoint.owner_id == owner_id,
            AgentExecutionCheckpoint.execution_id == execution.id,
            AgentExecutionCheckpoint.version == execution.checkpoint_version,
        ))
        if (
            execution.status not in {"running", "recovery_required"}
            or execution.ownership_generation != job_generation
            or execution.checkpoint_version < resume.resume_checkpoint_version
            or checkpoint is None
            # A live fenced worker needs to revalidate at the tool boundary after
            # it has durably marked the current step dispatching. Lease-expiry
            # recovery treats that phase as uncertain and never replays it.
            or checkpoint.phase not in {"step_completed", "dispatching"}
            or checkpoint.job_id != job_id
            or checkpoint.task_id != task.id
            or checkpoint.ownership_generation != execution.ownership_generation
            or checkpoint.reservation_generation != task.execution_generation
            or checkpoint.task_steps_sha256 != _steps_digest(task.steps_json or "[]")
        ):
            raise DelegationAdmissionError("Parent resume checkpoint is stale or has uncertain side effects.")
    validate_parent_resume(db, resume, registry=registry)
    control = db.get(SystemControlState, "global")
    if control is None or control.mode != "active":
        raise DelegationAdmissionError("Emergency Stop is active or control state is unavailable.")
    decision = SecurityAuthority(db).authorize(
        "agent_runtime",
        resource_summary="delegated_parent_resume",
        payload={"request_id": resume.request_id, "parent_execution_id": execution.id},
        allow_daily_policy=False,
    )
    if not decision.allowed:
        raise DelegationAdmissionError("SecurityAuthority denied parent resumption.")
    return job, task, execution


def authorize_claimed_parent_resume(
    session_factory: sessionmaker[Session], *, job_id: str, owner_id: str,
    worker_token: str, job_generation: int, registry: AgentRegistry,
) -> ParentResumeAuthorization:
    with session_factory() as db:
        try:
            db.execute(text("BEGIN IMMEDIATE"))
            resume = db.scalar(select(AgentParentResume).where(
                AgentParentResume.parent_job_id == job_id,
                AgentParentResume.owner_id == owner_id,
                AgentParentResume.state == "running",
                AgentParentResume.worker_generation == job_generation,
            ))
            if resume is None:
                raise DelegationAdmissionError("Parent resume intent is missing or belongs to another generation.")
            job, _task, execution = _assert_live_parent_resume(
                db, resume=resume, owner_id=owner_id, job_id=job_id,
                worker_token=worker_token, job_generation=job_generation, registry=registry,
            )
            db.commit()
            return ParentResumeAuthorization(
                resume_id=resume.id,
                request_id=resume.request_id,
                owner_id=owner_id,
                parent_execution_id=execution.id,
                parent_task_id=resume.parent_task_id,
                parent_job_id=job.id,
                yield_checkpoint_version=resume.yield_checkpoint_version,
                worker_generation=job_generation,
                result_digest=resume.result_digest,
            )
        except Exception:
            db.rollback()
            raise


def validate_running_parent_resume(
    session_factory: sessionmaker[Session], *, authorization: ParentResumeAuthorization,
    worker_token: str, job_generation: int, registry: AgentRegistry,
) -> None:
    with session_factory() as db:
        try:
            db.execute(text("BEGIN IMMEDIATE"))
            resume = db.get(AgentParentResume, authorization.resume_id)
            if (
                resume is None
                or resume.request_id != authorization.request_id
                or resume.result_digest != authorization.result_digest
                or authorization.worker_generation != job_generation
            ):
                raise DelegationAdmissionError("Parent resume authorization changed.")
            _assert_live_parent_resume(
                db, resume=resume, owner_id=authorization.owner_id,
                job_id=authorization.parent_job_id, worker_token=worker_token,
                job_generation=job_generation, registry=registry,
            )
            db.commit()
        except Exception:
            db.rollback()
            raise ExecutionFenceLost("Parent resume ownership or provenance changed.")


def _canonical_json(value: object) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def _digest(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def _child_result_payload(task: AgentTask) -> str:
    try:
        steps = json.loads(task.steps_json or "[]")
    except (TypeError, ValueError) as exc:
        raise DelegationAdmissionError("Persisted child result steps are malformed.") from exc
    if not isinstance(steps, list) or len(steps) > 4:
        raise DelegationAdmissionError("Persisted child result step count is invalid.")
    safe_results: list[dict[str, object]] = []
    for step in steps:
        if (
            not isinstance(step, dict)
            or type(step.get("id")) is not int
            or step.get("status") != "completed"
            or not isinstance(step.get("output"), (dict, list, str, int, float, bool, type(None)))
        ):
            raise DelegationAdmissionError("Child result contains an incomplete or malformed step.")
        safe_results.append({"step_id": step["id"], "output": step["output"]})
    payload = _canonical_json(safe_results)
    if len(payload) > _MAX_RESULT_CHARS:
        raise DelegationAdmissionError("Delegated child result exceeds the parent result limit.")
    return payload


def _result_manifest(
    db: Session, request: AgentDelegationRequest, *, parent_steps_digest: str,
    parent_step_id: int, parent_active_step_id: int | None,
) -> list[dict[str, object]]:
    edges = list(db.scalars(
        select(AgentDelegation)
        .where(AgentDelegation.request_id == request.id)
        .order_by(AgentDelegation.child_ordinal)
    ).all())
    if len(edges) != request.child_count or [edge.child_ordinal for edge in edges] != list(range(request.child_count)):
        raise DelegationAdmissionError("Delegated child batch is incomplete before parent resumption.")
    results: list[dict[str, object]] = []
    for edge in edges:
        task = db.scalar(select(AgentTask).where(
            AgentTask.id == edge.child_task_id, AgentTask.owner_id == request.owner_id,
        ))
        job = db.scalar(select(BackgroundJob).where(
            BackgroundJob.id == edge.child_job_id, BackgroundJob.owner_id == request.owner_id,
        ))
        execution = db.scalar(select(AgentExecution).where(
            AgentExecution.id == edge.child_execution_id, AgentExecution.owner_id == request.owner_id,
        ))
        if task is None or job is None or execution is None:
            raise DelegationAdmissionError("Delegated child result references are incomplete.")
        result_payload = _child_result_payload(task)
        checkpoint = db.scalar(select(AgentExecutionCheckpoint).where(
            AgentExecutionCheckpoint.execution_id == execution.id,
            AgentExecutionCheckpoint.owner_id == request.owner_id,
            AgentExecutionCheckpoint.version == execution.checkpoint_version,
        ))
        if (
            job.state != "succeeded"
            or task.status != "completed"
            or execution.status != "succeeded"
            or checkpoint is None
            or checkpoint.phase != "terminal"
            or checkpoint.job_id != job.id
            or checkpoint.task_id != task.id
            or checkpoint.execution_id != execution.id
            or checkpoint.ownership_generation != job.ownership_generation
            or checkpoint.ownership_generation != execution.ownership_generation
            or checkpoint.reservation_generation != task.execution_generation
            or checkpoint.task_steps_sha256 != _steps_digest(task.steps_json or "[]")
        ):
            raise DelegationAdmissionError("Delegated child has no coherent successful terminal result.")
        results.append({
            "ordinal": edge.child_ordinal,
            "delegation_id": edge.id,
            "task_id": task.id,
            "job_id": job.id,
            "execution_id": execution.id,
            "agent_id": edge.child_agent_id,
            "registry_version": edge.definition_version,
            "definition_fingerprint": edge.definition_fingerprint,
            "job_generation": job.ownership_generation,
            "execution_generation": execution.ownership_generation,
            "checkpoint_id": checkpoint.id,
            "checkpoint_version": checkpoint.version,
            "checkpoint_digest": checkpoint.task_steps_sha256,
            "result_payload": result_payload,
            "result_payload_digest": _digest(result_payload),
        })
    return [{
        "parent_steps_digest": parent_steps_digest,
        "parent_step_id": parent_step_id,
        "parent_active_step_id": parent_active_step_id,
    }, *results]


def _validate_result_manifest(
    db: Session, resume: AgentParentResume, *, registry: AgentRegistry,
) -> tuple[dict[str, object], ...]:
    request = db.get(AgentDelegationRequest, resume.request_id)
    parent = db.get(AgentExecution, resume.parent_execution_id)
    parent_task = db.get(AgentTask, resume.parent_task_id)
    parent_job = db.get(BackgroundJob, resume.parent_job_id)
    if (
        request is None or parent is None or parent_task is None or parent_job is None
        or request.owner_id != resume.owner_id
        or request.parent_execution_id != parent.id
        or request.parent_task_id != parent_task.id
        or request.parent_job_id != parent_job.id
        or request.parent_checkpoint_version + 1 != resume.yield_checkpoint_version
        or parent.owner_id != resume.owner_id
        or parent.task_id != parent_task.id
        or parent.job_id != parent_job.id
        or parent.parent_execution_id is not None
        or parent.root_execution_id != parent.id
        or parent.delegation_depth != 0
        or parent_task.owner_id != resume.owner_id
        or parent_task.last_execution_id != parent.id
        or parent_task.agent_id != parent.agent_id
        or parent_task.registry_version != parent.registry_version
        or parent_task.definition_fingerprint != parent.definition_fingerprint
        or parent_task.privacy_ceiling != parent.privacy_ceiling
        or parent_job.owner_id != resume.owner_id
        or parent_job.resource_key != parent_task.id
        or parent_job.job_type != "agent_task_execution"
        or request.status != "admitted"
        or request.child_count < 1
        or request.child_count > _MAX_DIRECT_CHILDREN
    ):
        raise DelegationAdmissionError("Persisted parent resume identity is inconsistent.")
    try:
        saved = json.loads(resume.result_manifest_json)
        if not isinstance(saved, list) or not saved or not isinstance(saved[0], dict):
            raise ValueError("manifest shape")
        parent_steps_digest = saved[0].get("parent_steps_digest")
        parent_step_id = saved[0].get("parent_step_id")
        parent_active_step_id = saved[0].get("parent_active_step_id")
        if (
            not isinstance(parent_steps_digest, str) or len(parent_steps_digest) != 64
            or type(parent_step_id) is not int
            or type(parent_active_step_id) is not int
        ):
            raise ValueError("parent digest")
    except (TypeError, ValueError) as exc:
        raise DelegationAdmissionError("Parent resume result manifest is malformed.") from exc

    yield_checkpoint = db.scalar(select(AgentExecutionCheckpoint).where(
        AgentExecutionCheckpoint.owner_id == resume.owner_id,
        AgentExecutionCheckpoint.job_id == parent_job.id,
        AgentExecutionCheckpoint.task_id == parent_task.id,
        AgentExecutionCheckpoint.execution_id == parent.id,
        AgentExecutionCheckpoint.version == resume.yield_checkpoint_version,
    ))
    if (
        yield_checkpoint is None
        or yield_checkpoint.phase != "waiting_child"
        or yield_checkpoint.next_step_index != parent_step_id
        or yield_checkpoint.active_step_id != parent_active_step_id
        or yield_checkpoint.delegation_request_id != request.id
        or yield_checkpoint.task_steps_sha256 != parent_steps_digest
    ):
        raise DelegationAdmissionError("Original yielded parent checkpoint cannot be proven.")

    edges = list(db.scalars(select(AgentDelegation).where(
        AgentDelegation.request_id == request.id,
    ).order_by(AgentDelegation.child_ordinal)).all())
    if len(edges) != request.child_count or len(saved) != len(edges) + 1:
        raise DelegationAdmissionError("Parent resume child result set is incomplete.")
    current: list[dict[str, object]] = [{
        "parent_steps_digest": parent_steps_digest,
        "parent_step_id": parent_step_id,
        "parent_active_step_id": parent_active_step_id,
    }]
    child_admissions: list[tuple[str, int, str]] = []
    parent_definition = None
    from app.agents.delegation import _resolve_definition

    parent_definition, parent_fingerprint = _resolve_definition(
        db, registry, parent.agent_id, parent.registry_version,
    )
    if parent_fingerprint != parent.definition_fingerprint:
        raise DelegationAdmissionError("Parent definition changed before resume.")
    for ordinal, edge in enumerate(edges):
        item = saved[ordinal + 1]
        if not isinstance(item, dict):
            raise DelegationAdmissionError("Parent resume child result entry is malformed.")
        task = db.scalar(select(AgentTask).where(AgentTask.id == edge.child_task_id, AgentTask.owner_id == resume.owner_id))
        job = db.scalar(select(BackgroundJob).where(BackgroundJob.id == edge.child_job_id, BackgroundJob.owner_id == resume.owner_id))
        execution = db.scalar(select(AgentExecution).where(AgentExecution.id == edge.child_execution_id, AgentExecution.owner_id == resume.owner_id))
        if task is None or job is None or execution is None:
            raise DelegationAdmissionError("Parent resume child records are missing.")
        child_definition, fingerprint = _resolve_definition(
            db, registry, edge.child_agent_id, edge.definition_version,
        )
        permissions = intersect_agent_permissions(
            parent_definition.capabilities, parent_definition.provider_preference,
            child_definition, parent.privacy_ceiling,
        )
        try:
            categories = json.loads(edge.effective_tool_categories_json)
            tool_ids = json.loads(edge.effective_tool_ids_json)
        except (TypeError, ValueError) as exc:
            raise DelegationAdmissionError("Persisted child permission ceiling is malformed.") from exc
        expected_provider = (
            "local" if parent.privacy_ceiling == "local_only"
            or parent_definition.provider_preference == "local"
            or child_definition.provider_preference == "local"
            else permissions.provider_preference
        )
        if (
            edge.owner_id != resume.owner_id
            or edge.parent_execution_id != parent.id
            or edge.parent_task_id != parent_task.id
            or edge.parent_step_id != request.parent_step_id
            or edge.parent_checkpoint_version != resume.yield_checkpoint_version
            or edge.root_execution_id != parent.id
            or edge.depth != 1
            or edge.status != "admitted"
            or edge.child_ordinal != ordinal
            or edge.child_agent_id not in parent_definition.allowed_child_agent_ids
            or edge.definition_fingerprint != fingerprint
            or edge.privacy_ceiling != permissions.privacy_ceiling
            or edge.provider_preference != expected_provider
            or not isinstance(categories, list)
            or not all(isinstance(category, str) for category in categories)
            or categories != sorted(set(categories))
            or not set(categories).issubset(permissions.allowed_tool_categories)
            or tool_ids != []
            or edge.context_access != "none"
            or edge.context_grant_id is not None
            or task.last_execution_id != execution.id
            or task.agent_id != edge.child_agent_id
            or task.registry_version != edge.definition_version
            or task.definition_fingerprint != edge.definition_fingerprint
            or task.privacy_ceiling != edge.privacy_ceiling
            or execution.task_id != task.id
            or execution.job_id != job.id
            or execution.parent_execution_id != parent.id
            or execution.root_execution_id != parent.id
            or execution.delegation_depth != 1
            or execution.definition_fingerprint != fingerprint
            or job.resource_key != task.id
            or job.job_type != "delegated_agent_task_execution"
            or job.state != "succeeded"
            or task.status != "completed"
            or execution.status != "succeeded"
        ):
            raise DelegationAdmissionError("Parent resume child lineage or permissions changed.")
        checkpoint = db.get(AgentExecutionCheckpoint, str(item.get("checkpoint_id", "")))
        result_payload = _child_result_payload(task)
        result_item = {
            "ordinal": ordinal,
            "delegation_id": edge.id,
            "task_id": task.id,
            "job_id": job.id,
            "execution_id": execution.id,
            "agent_id": edge.child_agent_id,
            "registry_version": edge.definition_version,
            "definition_fingerprint": edge.definition_fingerprint,
            "job_generation": job.ownership_generation,
            "execution_generation": execution.ownership_generation,
            "checkpoint_id": checkpoint.id if checkpoint else "",
            "checkpoint_version": checkpoint.version if checkpoint else -1,
            "checkpoint_digest": checkpoint.task_steps_sha256 if checkpoint else "",
            "result_payload": result_payload,
            "result_payload_digest": _digest(result_payload),
        }
        if (
            item != result_item
            or checkpoint is None
            or checkpoint.phase != "terminal"
            or checkpoint.version != execution.checkpoint_version
            or checkpoint.ownership_generation != job.ownership_generation
            or checkpoint.ownership_generation != execution.ownership_generation
            or checkpoint.reservation_generation != task.execution_generation
            or checkpoint.task_steps_sha256 != _steps_digest(task.steps_json or "[]")
        ):
            raise DelegationAdmissionError("Persisted child result no longer matches its resume manifest.")
        current.append(result_item)
        child_admissions.append((edge.child_agent_id, edge.definition_version, task.objective))
    from app.agents.delegation import ChildAdmission

    if _request_hash(tuple(ChildAdmission(agent, version, objective) for agent, version, objective in child_admissions)) != request.request_hash:
        raise DelegationAdmissionError("Child batch no longer matches its immutable request hash.")
    if current != saved or _digest(_canonical_json(current)) != resume.result_digest:
        raise DelegationAdmissionError("Child result digest does not match the persisted resume intent.")
    return tuple(item for item in current[1:] if isinstance(item, dict))


def start_parent_resume_checkpoint(
    session_factory: sessionmaker[Session],
    *,
    resume_id: str,
    task_id: str,
    owner_id: str,
    reservation,
    fence,
    registry: AgentRegistry,
) -> ExecutionCursor:
    """Commit the child result into the parent cursor once, before later work."""
    with session_factory() as db:
        try:
            db.execute(text("BEGIN IMMEDIATE"))
            task = _assert_live_claim(
                db, task_id=task_id, owner_id=owner_id, reservation=reservation, fence=fence, now=utcnow(),
            )
            resume = db.get(AgentParentResume, resume_id)
            parent = db.get(AgentExecution, task.last_execution_id)
            if (
                resume is None or parent is None
                or resume.owner_id != owner_id
                or resume.parent_task_id != task.id
                or resume.parent_execution_id != parent.id
                or resume.parent_job_id != fence.job_id
                or resume.state != "running"
                or resume.worker_generation != fence.generation
                or resume.resume_checkpoint_version is not None
                or task.status != "running"
                or parent.status != "waiting_children"
                or parent.checkpoint_version != resume.yield_checkpoint_version
                or parent.delegation_depth != 0
                or parent.root_execution_id != parent.id
            ):
                raise DelegationAdmissionError("Parent resume intent is stale or belongs to another execution.")
            results = validate_parent_resume(db, resume, registry=registry)
            request = db.get(AgentDelegationRequest, resume.request_id)
            current = db.scalar(select(AgentExecutionCheckpoint).where(
                AgentExecutionCheckpoint.owner_id == owner_id,
                AgentExecutionCheckpoint.execution_id == parent.id,
                AgentExecutionCheckpoint.version == resume.yield_checkpoint_version,
            ))
            if (
                request is None or current is None
                or current.phase != "waiting_child"
                or current.delegation_request_id != request.id
                or current.job_id != fence.job_id
                or current.task_id != task.id
                or current.ownership_generation != parent.ownership_generation
                or current.reservation_generation > reservation.generation - 1
                or current.task_steps_sha256 != _steps_digest(task.steps_json or "[]")
            ):
                raise DelegationAdmissionError("Parent yield checkpoint or reservation provenance changed.")
            try:
                steps = json.loads(task.steps_json or "[]")
            except (TypeError, ValueError) as exc:
                raise DelegationAdmissionError("Parent task plan is malformed.") from exc
            step_index = current.next_step_index
            if (
                not isinstance(steps, list)
                or step_index != request.parent_step_id
                or step_index < 0
                or step_index >= len(steps)
                or not isinstance(steps[step_index], dict)
                or steps[step_index].get("id") != current.active_step_id
            ):
                raise DelegationAdmissionError("Parent delegation step no longer matches the yield checkpoint.")
            serialized_result = _canonical_json([
                {
                    "agent_id": item["agent_id"],
                    "execution_id": item["execution_id"],
                    "result": json.loads(str(item["result_payload"])),
                }
                for item in results
            ])
            if len(serialized_result) > _MAX_RESULT_CHARS:
                raise DelegationAdmissionError("Delegated child summaries exceed the parent result limit.")
            steps[step_index]["status"] = "completed"
            steps[step_index]["output"] = {"delegated_children": json.loads(serialized_result)}
            steps_json = json.dumps(steps, ensure_ascii=False, separators=(",", ":"))
            new_version = current.version + 1
            changed = db.execute(update(AgentExecution).where(
                AgentExecution.id == parent.id,
                AgentExecution.owner_id == owner_id,
                AgentExecution.status == "waiting_children",
                AgentExecution.checkpoint_version == current.version,
                AgentExecution.ownership_generation == current.ownership_generation,
            ).values(
                status="running",
                ownership_generation=fence.generation,
                checkpoint_version=new_version,
                error_classification="",
                completed_at=None,
            ))
            if changed.rowcount != 1:
                raise DelegationAdmissionError("Parent execution resume lost its compare-and-set.")
            task_changed = db.execute(update(AgentTask).where(
                AgentTask.id == task.id,
                AgentTask.owner_id == owner_id,
                AgentTask.status == "running",
                AgentTask.last_execution_id == parent.id,
                AgentTask.execution_owner_id == reservation.owner_id,
                AgentTask.execution_token == reservation.token,
                AgentTask.execution_generation == reservation.generation,
                AgentTask.execution_lease_expires_at > utcnow(),
            ).values(steps_json=steps_json, updated_at=utcnow()))
            if task_changed.rowcount != 1:
                raise DelegationAdmissionError("Parent task reservation changed during resume checkpointing.")
            db.add(AgentExecutionCheckpoint(
                owner_id=owner_id,
                job_id=fence.job_id,
                task_id=task.id,
                execution_id=parent.id,
                version=new_version,
                ownership_generation=fence.generation,
                reservation_generation=reservation.generation,
                phase="step_completed",
                next_step_index=step_index + 1,
                active_step_id=None,
                task_steps_sha256=_steps_digest(steps_json),
                delegation_request_id=request.id,
                created_at=utcnow(),
            ))
            intent_changed = db.execute(update(AgentParentResume).where(
                AgentParentResume.id == resume.id,
                AgentParentResume.owner_id == owner_id,
                AgentParentResume.state == "running",
                AgentParentResume.worker_generation == fence.generation,
                AgentParentResume.resume_checkpoint_version.is_(None),
            ).values(resume_checkpoint_version=new_version, updated_at=utcnow()))
            if intent_changed.rowcount != 1:
                raise DelegationAdmissionError("Parent resume intent changed while committing its checkpoint.")
            db.commit()
            return ExecutionCursor(parent.id, new_version, step_index + 1, "step_completed")
        except Exception:
            db.rollback()
            raise


def validate_parent_resume(
    db: Session, resume: AgentParentResume, *, registry: AgentRegistry,
) -> tuple[dict[str, object], ...]:
    return _validate_result_manifest(db, resume, registry=registry)


def reconcile_parent_resumptions(
    session_factory: sessionmaker[Session],
    *, registry: AgentRegistry, max_pending: int, execution_timeout_seconds: int, batch_size: int = 50,
) -> int:
    """Queue/fail terminal child batches; one IMMEDIATE transaction per parent."""
    with session_factory() as db:
        candidates = list(db.scalars(select(AgentDelegationRequest.id).join(
            AgentExecution, AgentExecution.id == AgentDelegationRequest.parent_execution_id,
        ).where(
            AgentExecution.status == "waiting_children",
        ).order_by(AgentDelegationRequest.created_at, AgentDelegationRequest.id).limit(batch_size)).all())
    changed_count = 0
    for request_id in candidates:
        with session_factory() as db:
            try:
                db.execute(text("BEGIN IMMEDIATE"))
                request = db.get(AgentDelegationRequest, request_id)
                if request is None or db.scalar(select(AgentParentResume.id).where(
                    AgentParentResume.request_id == request_id,
                )) is not None:
                    db.rollback()
                    continue
                parent = db.get(AgentExecution, request.parent_execution_id)
                task = db.get(AgentTask, request.parent_task_id)
                job = db.get(BackgroundJob, request.parent_job_id)
                if (
                    parent is None or task is None or job is None
                    or parent.status != "waiting_children"
                    or task.status != "waiting_children"
                    or job.state != "waiting_children"
                    or parent.delegation_depth != 0
                ):
                    db.rollback()
                    continue
                edges = list(db.scalars(select(AgentDelegation).where(
                    AgentDelegation.request_id == request.id,
                ).order_by(AgentDelegation.child_ordinal)).all())
                child_jobs = [db.get(BackgroundJob, edge.child_job_id) for edge in edges]
                if len(edges) != request.child_count or any(child is None for child in child_jobs):
                    db.rollback()
                    continue
                if any(child.state not in {"succeeded", "failed", "cancelled"} for child in child_jobs if child is not None):
                    db.rollback()
                    continue
                integrity_error = False
                integrity_classification = "child_result_integrity_failed"
                yield_checkpoint = None
                try:
                    _validate_persisted_batch(db, request, registry=registry)
                    validate_plan_request(db, request, registry=registry)
                    yield_checkpoint = db.scalar(select(AgentExecutionCheckpoint).where(
                        AgentExecutionCheckpoint.owner_id == request.owner_id,
                        AgentExecutionCheckpoint.execution_id == parent.id,
                        AgentExecutionCheckpoint.version == request.parent_checkpoint_version + 1,
                    ))
                    if yield_checkpoint is None or yield_checkpoint.phase != "waiting_child":
                        raise DelegationAdmissionError("Parent yield checkpoint is unavailable.")
                    if all(child.state == "succeeded" for child in child_jobs if child is not None):
                        manifest = _result_manifest(
                            db, request,
                            parent_steps_digest=yield_checkpoint.task_steps_sha256,
                            parent_step_id=yield_checkpoint.next_step_index,
                            parent_active_step_id=yield_checkpoint.active_step_id,
                        )
                    else:
                        manifest = [{
                            "ordinal": edge.child_ordinal,
                            "delegation_id": edge.id,
                            "task_id": edge.child_task_id,
                            "job_id": edge.child_job_id,
                            "execution_id": edge.child_execution_id,
                            "job_state": child_jobs[edge.child_ordinal].state,
                        } for edge in edges]
                except PlanExecutionError as exc:
                    integrity_error = True
                    integrity_classification = exc.classification
                    manifest = [{"integrity": "rejected", "request_id": request.id}]
                except DelegationAdmissionError:
                    integrity_error = True
                    manifest = [{"integrity": "rejected", "request_id": request.id}]
                manifest_json = _canonical_json(manifest)
                result_digest = _digest(manifest_json)
                all_succeeded = (
                    not integrity_error
                    and all(child.state == "succeeded" for child in child_jobs if child is not None)
                )
                cancelled = any(child.state == "cancelled" for child in child_jobs if child is not None)
                now = utcnow()
                resume_state = "queued" if all_succeeded else (
                    "failed" if integrity_error else ("cancelled" if cancelled else "failed")
                )
                resume = AgentParentResume(
                    id=str(uuid4()),
                    owner_id=request.owner_id,
                    request_id=request.id,
                    parent_execution_id=parent.id,
                    parent_task_id=task.id,
                    parent_job_id=job.id,
                    yield_checkpoint_version=request.parent_checkpoint_version + 1,
                    result_manifest_json=manifest_json,
                    result_digest=result_digest,
                    state=resume_state,
                    created_at=now,
                    updated_at=now,
                    completed_at=None if all_succeeded else now,
                    error_classification="" if all_succeeded else (
                        integrity_classification if integrity_error else (
                            "delegated_child_cancelled" if cancelled else "delegated_child_failed"
                        )
                    ),
                )
                db.add(resume)
                if all_succeeded:
                    control = db.get(SystemControlState, "global")
                    if control is None or control.mode != "active":
                        db.rollback()
                        continue
                    decision = SecurityAuthority(db).authorize(
                        "agent_runtime", resource_summary="delegated_parent_resume_queue",
                        payload={"parent_execution_id": parent.id, "request_id": request.id},
                        allow_daily_policy=False,
                    )
                    if not decision.allowed:
                        db.rollback()
                        continue
                    if parent.started_at is None or now > parent.started_at + timedelta(seconds=execution_timeout_seconds):
                        all_succeeded = False
                        resume.state = "failed"
                        resume.completed_at = now
                        resume.error_classification = "parent_execution_deadline_expired"
                    elif request.child_count > _MAX_DIRECT_CHILDREN or int(db.scalar(select(func.count()).select_from(
                        AgentDelegation
                    ).where(AgentDelegation.root_execution_id == parent.id)) or 0) > _MAX_ROOT_DESCENDANTS:
                        all_succeeded = False
                        resume.state = "failed"
                        resume.completed_at = now
                        resume.error_classification = "delegation_budget_exceeded"
                    elif count_pending_jobs(db, request.owner_id) >= max_pending:
                        db.rollback()
                        continue
                if all_succeeded:
                    changed = db.execute(update(BackgroundJob).where(
                        BackgroundJob.id == job.id,
                        BackgroundJob.owner_id == request.owner_id,
                        BackgroundJob.job_type == "agent_task_execution",
                        BackgroundJob.state == "waiting_children",
                        BackgroundJob.ownership_generation == parent.ownership_generation,
                        BackgroundJob.cancellation_requested_at.is_(None),
                        BackgroundJob.worker_token.is_(None),
                        BackgroundJob.lease_expires_at.is_(None),
                    ).values(state="queued", completed_at=None, next_retry_at=None, updated_at=now))
                    if changed.rowcount != 1:
                        db.rollback()
                        continue
                    _event(db, job, "parent_resume_queued", "Verified child results queued the exact yielded parent execution.")
                else:
                    terminal_state = "cancelled" if resume.state == "cancelled" else "failed"
                    terminal_version = parent.checkpoint_version + 1
                    db.add(AgentExecutionCheckpoint(
                        owner_id=request.owner_id,
                        job_id=job.id,
                        task_id=task.id,
                        execution_id=parent.id,
                        version=terminal_version,
                        ownership_generation=parent.ownership_generation,
                        reservation_generation=task.execution_generation,
                        phase="terminal",
                        next_step_index=yield_checkpoint.next_step_index if yield_checkpoint else 0,
                        active_step_id=None,
                        task_steps_sha256=_steps_digest(task.steps_json or "[]"),
                        delegation_request_id=request.id,
                        created_at=now,
                    ))
                    execution_changed = db.execute(update(AgentExecution).where(
                        AgentExecution.id == parent.id,
                        AgentExecution.owner_id == request.owner_id,
                        AgentExecution.status == "waiting_children",
                        AgentExecution.checkpoint_version == parent.checkpoint_version,
                    ).values(
                        status=terminal_state,
                        checkpoint_version=terminal_version,
                        completed_at=now,
                        error_classification=resume.error_classification,
                    ))
                    task_changed = db.execute(update(AgentTask).where(
                        AgentTask.id == task.id,
                        AgentTask.owner_id == request.owner_id,
                        AgentTask.status == "waiting_children",
                        AgentTask.last_execution_id == parent.id,
                    ).values(
                        status=terminal_state,
                        result_summary="Delegated child batch ended without a fully successful result; parent was not resumed.",
                        updated_at=now,
                    ))
                    job_changed = db.execute(update(BackgroundJob).where(
                        BackgroundJob.id == job.id,
                        BackgroundJob.owner_id == request.owner_id,
                        BackgroundJob.state == "waiting_children",
                        BackgroundJob.ownership_generation == parent.ownership_generation,
                    ).values(
                        state=terminal_state,
                        completed_at=now,
                        updated_at=now,
                        error_classification=resume.error_classification,
                        error_summary="Delegated child batch ended without a fully successful result; parent was not resumed.",
                    ))
                    if execution_changed.rowcount != 1 or task_changed.rowcount != 1 or job_changed.rowcount != 1:
                        db.rollback()
                        continue
                    _event(db, job, "parent_resume_rejected", resume.error_classification)
                    record_plan_root_outcome(
                        db,
                        job_id=job.id,
                        owner_id=request.owner_id,
                        status=terminal_state,
                        classification=resume.error_classification,
                    )
                db.commit()
                changed_count += 1
            except Exception:
                db.rollback()
                raise
    return changed_count
