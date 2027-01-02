from __future__ import annotations

import json
from typing import Any

from sqlalchemy import select, text, update
from sqlalchemy.orm import Session, sessionmaker

from app.agents.delegation import _steps_digest
from app.agents.plan_approval import (
    PlanApprovalError,
    _read_bound_plan,
    append_plan_event,
    validate_decomposition_snapshot,
)
from app.agents.registry import AgentRegistry
from app.jobs.service import utcnow
from app.models.entities import (
    AgentDelegation,
    AgentDelegationRequest,
    AgentExecution,
    AgentExecutionCheckpoint,
    AgentPlanApproval,
    AgentPlanEvent,
    AgentPlanRevision,
    AgentParentResume,
    AgentTask,
    AgentDelegationJobClaim,
    BackgroundJob,
    BackgroundJobEvent,
)
from app.security.zones import sanitize_sensitive_text


class PlanExecutionError(PermissionError):
    """A safe rejection of an invalid or ineligible approved-plan child."""

    def __init__(self, message: str, *, classification: str = "child_result_integrity_failed") -> None:
        super().__init__(message)
        self.classification = classification


def _plan_for_request(
    db: Session,
    request: AgentDelegationRequest,
    *,
    registry: AgentRegistry,
) -> tuple[AgentPlanApproval, dict[str, Any]] | None:
    root = db.scalar(select(AgentTask).where(
        AgentTask.id == request.parent_task_id,
        AgentTask.owner_id == request.owner_id,
    ))
    if root is None:
        raise PlanExecutionError("Approved plan root is unavailable.")
    approval = db.scalar(select(AgentPlanApproval).where(
        AgentPlanApproval.owner_id == request.owner_id,
        AgentPlanApproval.root_task_id == root.id,
    ))
    if root.decomposition_status == "not_required":
        if approval is not None and approval.admission_request_id is not None:
            raise PlanExecutionError(
                "Approved plan root lifecycle no longer matches its admission.",
                classification="plan_admission_invalid",
            )
        return None
    if (
        approval is None
        or approval.status != "approved"
        or root.decomposition_status != "approved"
        or approval.admission_request_id != request.id
        or approval.plan_fingerprint != root.decomposition_fingerprint
        or approval.binding_sha256 != root.decomposition_fingerprint
        or request.status != "admitted"
        or request.owner_id != root.owner_id
        or request.parent_task_id != root.id
    ):
        raise PlanExecutionError(
            "Approved plan admission binding is missing or inconsistent.",
            classification="plan_admission_invalid",
        )
    try:
        snapshot = validate_decomposition_snapshot(
            db,
            root,
            owner_id=request.owner_id,
            expected_fingerprint=approval.plan_fingerprint,
            registry=registry,
            require_delegation_policy=True,
        )
    except PlanApprovalError as exc:
        raise PlanExecutionError(
            "Approved plan no longer matches current registry or permission state.",
            classification="plan_revalidation_failed",
        ) from exc
    items = snapshot.plan.get("tasks")
    if not isinstance(items, list) or len(items) != request.child_count:
        raise PlanExecutionError(
            "Approved plan task count no longer matches its admission.",
            classification="plan_admission_invalid",
        )
    return approval, snapshot.plan


def validate_plan_request(
    db: Session,
    request: AgentDelegationRequest,
    *,
    registry: AgentRegistry,
) -> bool:
    return _plan_for_request(db, request, registry=registry) is not None


def _assert_successful_dependency(
    db: Session,
    edge: AgentDelegation,
    *,
    owner_id: str,
) -> None:
    task = db.scalar(select(AgentTask).where(
        AgentTask.id == edge.child_task_id,
        AgentTask.owner_id == owner_id,
    ))
    job = db.scalar(select(BackgroundJob).where(
        BackgroundJob.id == edge.child_job_id,
        BackgroundJob.owner_id == owner_id,
    ))
    execution = db.scalar(select(AgentExecution).where(
        AgentExecution.id == edge.child_execution_id,
        AgentExecution.owner_id == owner_id,
    ))
    if (
        task is None or job is None or execution is None
        or task.last_execution_id != execution.id
        or task.agent_id != edge.child_agent_id
        or task.registry_version != edge.definition_version
        or task.definition_fingerprint != edge.definition_fingerprint
        or job.resource_key != task.id
        or job.job_type != "delegated_agent_task_execution"
        or job.state != "succeeded"
        or job.completed_at is None
        or job.worker_token is not None
        or job.lease_expires_at is not None
        or task.status != "completed"
        or task.execution_owner_id is not None
        or task.execution_token is not None
        or task.execution_lease_expires_at is not None
        or execution.status != "succeeded"
        or execution.task_id != task.id
        or execution.job_id != job.id
        or execution.completed_at is None
        or execution.ownership_generation != job.ownership_generation
        or execution.checkpoint_version < 1
    ):
        raise PlanExecutionError("A required subtask has no verified successful result.")
    checkpoint = db.scalar(select(AgentExecutionCheckpoint).where(
        AgentExecutionCheckpoint.owner_id == owner_id,
        AgentExecutionCheckpoint.job_id == job.id,
        AgentExecutionCheckpoint.task_id == task.id,
        AgentExecutionCheckpoint.execution_id == execution.id,
        AgentExecutionCheckpoint.version == execution.checkpoint_version,
    ))
    if (
        checkpoint is None
        or checkpoint.phase != "terminal"
        or checkpoint.ownership_generation != job.ownership_generation
        or checkpoint.ownership_generation != execution.ownership_generation
        or checkpoint.reservation_generation != task.execution_generation
        or checkpoint.task_steps_sha256 != _steps_digest(task.steps_json or "[]")
    ):
        raise PlanExecutionError("A required subtask result checkpoint cannot be verified.")


def validate_plan_child_admission(
    db: Session,
    request: AgentDelegationRequest,
    edge: AgentDelegation,
    *,
    registry: AgentRegistry,
) -> bool:
    """Revalidate a plan child and require successful completion of its dependencies."""
    plan_binding = _plan_for_request(db, request, registry=registry)
    if plan_binding is None:
        return False
    _approval, plan = plan_binding
    tasks = plan["tasks"]
    ordinal = edge.child_ordinal
    if type(ordinal) is not int or ordinal < 0 or ordinal >= len(tasks):
        raise PlanExecutionError("Plan child ordinal is outside the approved plan.")
    item = tasks[ordinal]
    assigned = item.get("assigned_agent") if isinstance(item, dict) else None
    child_task = db.scalar(select(AgentTask).where(
        AgentTask.id == edge.child_task_id,
        AgentTask.owner_id == request.owner_id,
    ))
    if (
        not isinstance(item, dict)
        or not isinstance(assigned, dict)
        or child_task is None
        or edge.child_agent_id != assigned.get("agent_id")
        or edge.definition_version != assigned.get("registry_version")
        or child_task.agent_id != assigned.get("agent_id")
        or child_task.registry_version != assigned.get("registry_version")
        or child_task.objective != item.get("description")
    ):
        raise PlanExecutionError("Plan child assignment no longer matches its admitted identity.")
    dependencies = item.get("depends_on")
    if not isinstance(dependencies, list) or not all(isinstance(value, str) for value in dependencies):
        raise PlanExecutionError("Approved plan dependencies are malformed.")
    task_ordinals = {
        plan_item.get("id"): index
        for index, plan_item in enumerate(tasks)
        if isinstance(plan_item, dict) and isinstance(plan_item.get("id"), str)
    }
    edges = list(db.scalars(select(AgentDelegation).where(
        AgentDelegation.request_id == request.id,
        AgentDelegation.owner_id == request.owner_id,
    ).order_by(AgentDelegation.child_ordinal)).all())
    if len(edges) != request.child_count:
        raise PlanExecutionError("Admitted plan child set is incomplete.")
    for dependency in dependencies:
        dependency_ordinal = task_ordinals.get(dependency)
        if dependency_ordinal is None or dependency_ordinal >= ordinal:
            raise PlanExecutionError("Approved plan dependency order is invalid.")
        _assert_successful_dependency(
            db,
            edges[dependency_ordinal],
            owner_id=request.owner_id,
        )
    return True


def next_approved_plan_child_job(db: Session, *, owner_id: str | None = None) -> tuple[str, str] | None:
    """Return the earliest queued child for an explicitly admitted plan."""
    statement = (
        select(BackgroundJob.id, BackgroundJob.owner_id)
        .join(AgentDelegation, AgentDelegation.child_job_id == BackgroundJob.id)
        .join(AgentDelegationRequest, AgentDelegationRequest.id == AgentDelegation.request_id)
        .join(AgentTask, AgentTask.id == AgentDelegationRequest.parent_task_id)
        .join(
            AgentPlanApproval,
            AgentPlanApproval.admission_request_id == AgentDelegationRequest.id,
        )
        .outerjoin(AgentDelegationJobClaim, AgentDelegationJobClaim.job_id == BackgroundJob.id)
        .where(
            BackgroundJob.job_type == "delegated_agent_task_execution",
            BackgroundJob.state == "queued",
            BackgroundJob.cancellation_requested_at.is_(None),
            AgentDelegation.owner_id == BackgroundJob.owner_id,
            AgentDelegationRequest.owner_id == BackgroundJob.owner_id,
            AgentTask.owner_id == BackgroundJob.owner_id,
            AgentPlanApproval.owner_id == BackgroundJob.owner_id,
            AgentPlanApproval.root_task_id == AgentDelegationRequest.parent_task_id,
            AgentTask.decomposition_status == "approved",
            AgentTask.decomposition_fingerprint == AgentPlanApproval.plan_fingerprint,
            AgentPlanApproval.status == "approved",
            (AgentDelegationJobClaim.job_id.is_(None))
            | (AgentDelegationJobClaim.lease_expires_at <= utcnow()),
        )
        .order_by(AgentDelegation.child_ordinal, BackgroundJob.created_at, BackgroundJob.id)
    )
    if owner_id is not None:
        statement = statement.where(
            BackgroundJob.owner_id == owner_id,
            AgentDelegation.owner_id == owner_id,
            AgentDelegationRequest.owner_id == owner_id,
            AgentPlanApproval.owner_id == owner_id,
        )
    with db.no_autoflush:
        row = db.execute(statement.limit(1)).first()
    return (row[0], row[1]) if row is not None else None


def record_plan_event(
    db: Session,
    *,
    request_id: str,
    owner_id: str,
    event_type: str,
    detail: dict[str, Any],
    deduplicate: bool = True,
) -> None:
    request = db.get(AgentDelegationRequest, request_id)
    if request is None or request.owner_id != owner_id:
        return
    approval = db.scalar(select(AgentPlanApproval).where(
        AgentPlanApproval.owner_id == owner_id,
        AgentPlanApproval.root_task_id == request.parent_task_id,
        AgentPlanApproval.admission_request_id == request.id,
        AgentPlanApproval.plan_fingerprint.is_not(None),
    ))
    if approval is None:
        return
    detail_json = json.dumps(detail, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    if sanitize_sensitive_text(detail_json) != detail_json:
        detail_json = '{"redacted":true}'
    if deduplicate and db.scalar(select(AgentPlanEvent.id).where(
        AgentPlanEvent.approval_id == approval.id,
        AgentPlanEvent.event_type == event_type,
        AgentPlanEvent.detail_json == detail_json,
    ).limit(1)) is not None:
        return
    append_plan_event(db, approval, event_type, detail=detail)


def record_plan_child_outcome(
    db: Session,
    *,
    request_id: str,
    delegation_id: str,
    task_id: str,
    execution_id: str,
    owner_id: str,
    status: str,
    classification: str,
) -> None:
    edge = db.get(AgentDelegation, delegation_id)
    if (
        edge is None
        or edge.owner_id != owner_id
        or edge.request_id != request_id
        or edge.child_task_id != task_id
        or edge.child_execution_id != execution_id
    ):
        return
    event_type = {
        "succeeded": "subtask_completed",
        "failed": "subtask_failed",
        "cancelled": "subtask_cancelled",
    }.get(status)
    if event_type is not None:
        record_plan_event(
            db,
            request_id=request_id,
            owner_id=owner_id,
            event_type=event_type,
            detail={
                "ordinal": edge.child_ordinal,
                "status": status,
                "classification": classification,
            },
        )


def record_plan_root_outcome(
    db: Session,
    *,
    job_id: str,
    owner_id: str,
    status: str,
    classification: str,
) -> None:
    job = db.scalar(select(BackgroundJob).where(
        BackgroundJob.id == job_id,
        BackgroundJob.owner_id == owner_id,
        BackgroundJob.job_type == "agent_task_execution",
    ))
    if job is None:
        return
    approval = db.scalar(select(AgentPlanApproval).where(
        AgentPlanApproval.owner_id == owner_id,
        AgentPlanApproval.root_task_id == job.resource_key,
    ))
    if approval is None or approval.admission_request_id is None:
        return
    event_type = {
        "succeeded": "orchestration_completed",
        "failed": "orchestration_failed",
        "cancelled": "orchestration_cancelled",
    }.get(status)
    if event_type is not None:
        record_plan_event(
            db,
            request_id=approval.admission_request_id,
            owner_id=owner_id,
            event_type=event_type,
            detail={"status": status, "classification": classification},
        )
        revision = db.scalar(select(AgentPlanRevision).where(
            AgentPlanRevision.owner_id == owner_id,
            AgentPlanRevision.revision_task_id == approval.root_task_id,
        ))
        if revision is not None:
            revision.status = {
                "succeeded": "completed",
                "failed": "failed",
                "cancelled": "cancelled",
            }[status]


def reconcile_plan_children(
    session_factory: sessionmaker[Session],
    *,
    registry: AgentRegistry,
    batch_size: int = 50,
) -> int:
    """Stop queued plan descendants after a failure or plan revalidation error."""
    with session_factory() as db:
        request_ids = list(db.scalars(
            select(AgentDelegationRequest.id)
            .join(AgentPlanApproval, AgentPlanApproval.admission_request_id == AgentDelegationRequest.id)
            .join(AgentExecution, AgentExecution.id == AgentDelegationRequest.parent_execution_id)
            .where(
                AgentDelegationRequest.owner_id == AgentPlanApproval.owner_id,
                AgentExecution.status == "waiting_children",
            )
            .order_by(AgentDelegationRequest.created_at, AgentDelegationRequest.id)
            .limit(batch_size)
        ).all())

    changed_count = 0
    for request_id in request_ids:
        with session_factory() as db:
            try:
                db.execute(text("BEGIN IMMEDIATE"))
                request = db.get(AgentDelegationRequest, request_id)
                if request is None:
                    db.rollback()
                    continue
                parent = db.get(AgentExecution, request.parent_execution_id)
                root = db.get(AgentTask, request.parent_task_id)
                if (
                    parent is None or root is None
                    or parent.owner_id != request.owner_id
                    or parent.status != "waiting_children"
                    or root.owner_id != request.owner_id
                    or root.status != "waiting_children"
                ):
                    db.rollback()
                    continue
                edges = list(db.scalars(select(AgentDelegation).where(
                    AgentDelegation.request_id == request.id,
                    AgentDelegation.owner_id == request.owner_id,
                ).order_by(AgentDelegation.child_ordinal)).all())
                jobs = [db.get(BackgroundJob, edge.child_job_id) for edge in edges]
                if len(edges) != request.child_count or any(job is None for job in jobs):
                    db.rollback()
                    continue

                failure_reason = ""
                failed_ordinal: int | None = None
                try:
                    _plan_for_request(db, request, registry=registry)
                    for edge, job in zip(edges, jobs):
                        if job is None:
                            continue
                        if job.state in {"failed", "cancelled"}:
                            failure_reason = (
                                "delegated_child_cancelled"
                                if job.state == "cancelled"
                                else "delegated_child_failed"
                            )
                            failed_ordinal = edge.child_ordinal
                            record_plan_event(
                                db,
                                request_id=request.id,
                                owner_id=request.owner_id,
                                event_type="subtask_cancelled" if job.state == "cancelled" else "subtask_failed",
                                detail={
                                    "ordinal": edge.child_ordinal,
                                    "status": job.state,
                                    "classification": job.error_classification,
                                },
                            )
                            break
                        if job.state == "succeeded":
                            _assert_successful_dependency(db, edge, owner_id=request.owner_id)
                            record_plan_event(
                                db,
                                request_id=request.id,
                                owner_id=request.owner_id,
                                event_type="subtask_completed",
                                detail={"ordinal": edge.child_ordinal, "status": "succeeded"},
                            )
                except PlanExecutionError as exc:
                    failure_reason = exc.classification

                if not failure_reason:
                    db.rollback()
                    continue

                now = utcnow()
                for edge, child_job in zip(edges, jobs):
                    if child_job is None:
                        continue
                    if child_job.state in {"queued", "retry_wait"}:
                        child_task = db.get(AgentTask, edge.child_task_id)
                        child_execution = db.get(AgentExecution, edge.child_execution_id)
                        if (
                            child_task is None or child_execution is None
                            or child_task.owner_id != request.owner_id
                            or child_execution.owner_id != request.owner_id
                        ):
                            raise PlanExecutionError("Pending plan child identity is inconsistent.")
                        changed = db.execute(update(BackgroundJob).where(
                            BackgroundJob.id == child_job.id,
                            BackgroundJob.owner_id == request.owner_id,
                            BackgroundJob.state.in_(("queued", "retry_wait")),
                            BackgroundJob.cancellation_requested_at.is_(None),
                        ).values(
                            state="cancelled",
                            completed_at=now,
                            updated_at=now,
                            worker_token=None,
                            lease_expires_at=None,
                            next_retry_at=None,
                            cancellation_requested_at=now,
                            error_classification=failure_reason,
                            error_summary="A required plan dependency did not complete successfully; this subtask was not started.",
                        ))
                        if changed.rowcount == 1:
                            if (
                                child_task.status != "planned"
                                or child_task.execution_token is not None
                                or child_execution.status != "admitted"
                                or child_execution.ownership_generation != 0
                                or child_execution.checkpoint_version != 0
                            ):
                                raise PlanExecutionError("Pending plan child was not in its pristine admitted state.")
                            child_task.status = "cancelled"
                            child_task.requires_approval = False
                            child_task.result_summary = "Subtask not started because a required dependency did not complete."
                            child_task.updated_at = now
                            child_execution.status = "cancelled"
                            child_execution.error_classification = failure_reason
                            child_execution.completed_at = now
                            db.add(BackgroundJobEvent(
                                job_id=child_job.id,
                                owner_id=request.owner_id,
                                event_type="cancelled_by_plan_dependency",
                                detail="Subtask was not started because a required dependency did not complete.",
                                created_at=now,
                            ))
                            record_plan_event(
                                db,
                                request_id=request.id,
                                owner_id=request.owner_id,
                                event_type="subtask_cancelled",
                                detail={"ordinal": edge.child_ordinal, "reason": failure_reason},
                            )
                            changed_count += 1
                    elif child_job.state == "running" and (
                        failed_ordinal is None or edge.child_ordinal > failed_ordinal
                    ) and child_job.cancellation_requested_at is None:
                        db.execute(update(BackgroundJob).where(
                            BackgroundJob.id == child_job.id,
                            BackgroundJob.owner_id == request.owner_id,
                            BackgroundJob.state == "running",
                            BackgroundJob.cancellation_requested_at.is_(None),
                        ).values(cancellation_requested_at=now, updated_at=now))
                record_plan_event(
                    db,
                    request_id=request.id,
                    owner_id=request.owner_id,
                    event_type="orchestration_stopped",
                    detail={"reason": failure_reason, "failed_ordinal": failed_ordinal},
                )
                db.commit()
            except Exception:
                db.rollback()
                raise
    return changed_count


def _safe_failure(classification: str) -> str:
    return {
        "delegated_child_failed": "A required subtask failed; dependent subtasks were not started.",
        "delegated_child_cancelled": "A required subtask was cancelled; the parent was not resumed.",
        "child_result_integrity_failed": "A subtask result could not be verified; the parent was not resumed.",
        "plan_revalidation_failed": "The approved plan no longer matches current agent or permission state.",
        "emergency_stop": "Execution was stopped by Emergency Stop.",
        "owner_cancelled": "Execution was cancelled by the owner.",
        "delegated_execution_uncertain": "Execution outcome is uncertain; automatic replay was disabled.",
        "lease_expired_uncertain_checkpoint": "Execution outcome is uncertain; automatic replay was disabled.",
    }.get(classification, "Execution stopped safely; no further subtasks will run.")


def decomposition_execution_status(
    db: Session,
    *,
    task_id: str,
    owner_id: str,
) -> dict[str, Any]:
    root = db.scalar(select(AgentTask).where(
        AgentTask.id == task_id,
        AgentTask.owner_id == owner_id,
    ))
    approval = db.scalar(select(AgentPlanApproval).where(
        AgentPlanApproval.root_task_id == task_id,
        AgentPlanApproval.owner_id == owner_id,
    ))
    if root is None or approval is None:
        raise PlanExecutionError("Decomposition plan is unavailable for this owner.")
    revision = db.scalar(select(AgentPlanRevision).where(
        AgentPlanRevision.owner_id == owner_id,
        AgentPlanRevision.revision_task_id == root.id,
    ))
    if (
        approval.binding_sha256 != approval.plan_fingerprint
        or root.decomposition_fingerprint != approval.plan_fingerprint
        or root.decomposition_status != approval.status
    ):
        return {
            "root_task_id": root.id,
            "plan_fingerprint": approval.plan_fingerprint,
            "approval_status": approval.status,
            "orchestration_status": "blocked",
            "current_subtask_id": None,
            "safe_failure_explanation": "The persisted plan approval binding could not be verified.",
            "tasks": [],
        }
    try:
        plan = _read_bound_plan(
            root,
            owner_id=owner_id,
            expected_fingerprint=approval.plan_fingerprint,
        )
    except PlanApprovalError as exc:
        return {
            "root_task_id": root.id,
            "plan_fingerprint": approval.plan_fingerprint,
            "approval_status": approval.status,
            "orchestration_status": "blocked",
            "current_subtask_id": None,
            "safe_failure_explanation": "The persisted plan snapshot could not be verified.",
            "tasks": [],
        }
    plan_items = plan.get("tasks")
    if not isinstance(plan_items, list):
        raise PlanExecutionError("Persisted plan task list is malformed.")
    request = db.get(AgentDelegationRequest, approval.admission_request_id) if approval.admission_request_id else None
    if approval.admission_request_id and (
        request is None
        or request.owner_id != owner_id
        or request.parent_task_id != root.id
        or request.status != "admitted"
    ):
        raise PlanExecutionError("Persisted plan admission identity is inconsistent.")
    edges = list(db.scalars(select(AgentDelegation).where(
        AgentDelegation.request_id == request.id,
        AgentDelegation.owner_id == owner_id,
    ).order_by(AgentDelegation.child_ordinal)).all()) if request is not None else []
    if request is not None and (
        request.child_count != len(plan_items)
        or len(edges) != request.child_count
        or [edge.child_ordinal for edge in edges] != list(range(request.child_count))
    ):
        raise PlanExecutionError("Persisted plan child set is incomplete.")
    root_job = db.scalar(select(BackgroundJob).where(
        BackgroundJob.owner_id == owner_id,
        BackgroundJob.job_type == "agent_task_execution",
        BackgroundJob.resource_key == root.id,
        BackgroundJob.state.in_(("queued", "retry_wait", "running", "waiting_children")),
    ).order_by(BackgroundJob.created_at.desc()).limit(1))

    item_rows: list[dict[str, Any]] = []
    for ordinal, item in enumerate(plan_items):
        if not isinstance(item, dict):
            raise PlanExecutionError("Persisted plan task entry is malformed.")
        assigned = item.get("assigned_agent")
        if (
            not isinstance(item.get("id"), str)
            or type(item.get("execution_order")) is not int
            or not isinstance(assigned, dict)
            or not isinstance(assigned.get("agent_id"), str)
            or type(assigned.get("registry_version")) is not int
        ):
            raise PlanExecutionError("Persisted plan task identity is malformed.")
        edge = edges[ordinal] if ordinal < len(edges) and edges[ordinal].child_ordinal == ordinal else None
        child_task = db.get(AgentTask, edge.child_task_id) if edge is not None else None
        child_job = db.get(BackgroundJob, edge.child_job_id) if edge is not None else None
        if (
            edge is not None
            and (
                child_task is None or child_job is None
                or edge.owner_id != owner_id
                or child_task.owner_id != owner_id
                or child_job.owner_id != owner_id
            )
        ):
            raise PlanExecutionError("Persisted plan child identity is inconsistent.")
        classification = child_job.error_classification if child_job is not None else ""
        state = "pending"
        if child_job is not None:
            if child_job.state == "succeeded" and child_task is not None and child_task.status == "completed":
                state = "completed"
            elif child_job.state == "failed" or (child_task is not None and child_task.status == "failed"):
                state = "failed"
            elif child_job.state == "cancelled" or (child_task is not None and child_task.status == "cancelled"):
                state = "cancelled"
            elif child_job.state in {"running", "waiting_children"} or (
                child_task is not None and child_task.status in {"running", "waiting_children"}
            ):
                state = "running"
        item_rows.append({
            "plan_task_id": item.get("id", ""),
            "child_task_id": edge.child_task_id if edge is not None else None,
            "execution_order": item.get("execution_order", ordinal + 1),
            "assigned_agent_id": assigned.get("agent_id", ""),
            "registry_version": assigned.get("registry_version", 0),
            "status": state,
            "safe_failure_explanation": _safe_failure(classification) if state in {"failed", "cancelled"} else None,
        })

    current = next((row["plan_task_id"] for row in item_rows if row["status"] == "running"), None)
    if current is None and approval.admission_request_id:
        current = next((row["plan_task_id"] for row in item_rows if row["status"] == "pending"), None)

    failure_classification = ""
    resume = db.scalar(select(AgentParentResume).where(
        AgentParentResume.owner_id == owner_id,
        AgentParentResume.parent_task_id == root.id,
    ).order_by(AgentParentResume.created_at.desc()).limit(1))
    if resume is not None:
        failure_classification = resume.error_classification
    if not failure_classification:
        outcome_event = db.scalar(select(AgentPlanEvent).where(
            AgentPlanEvent.approval_id == approval.id,
            AgentPlanEvent.event_type.in_((
                "orchestration_failed",
                "orchestration_cancelled",
                "orchestration_stopped",
            )),
        ).order_by(AgentPlanEvent.created_at.desc(), AgentPlanEvent.id.desc()).limit(1))
        if outcome_event is not None:
            try:
                event_detail = json.loads(outcome_event.detail_json)
            except (TypeError, ValueError):
                event_detail = {}
            if isinstance(event_detail, dict):
                classification = event_detail.get("classification", event_detail.get("reason", ""))
                if isinstance(classification, str):
                    failure_classification = classification
    if not failure_classification:
        for edge in edges:
            child_job = db.get(BackgroundJob, edge.child_job_id)
            if child_job is not None and child_job.state in {"failed", "cancelled"}:
                failure_classification = child_job.error_classification
                break

    if approval.status != "approved":
        overall = "not_started"
    elif approval.admission_request_id is None:
        overall = (
            "admitting"
            if root_job is not None and root_job.state in {"queued", "retry_wait", "running", "waiting_children"}
            else "not_started"
        )
    elif root.status == "completed":
        overall = "completed"
    elif root.status == "failed":
        overall = "failed"
    elif root.status == "cancelled":
        overall = "cancelled"
    elif any(row["status"] == "failed" for row in item_rows):
        overall = "failed"
    elif any(row["status"] == "running" for row in item_rows):
        overall = "running"
    elif any(row["status"] == "pending" for row in item_rows):
        overall = "queued"
    else:
        overall = "running"
    safe_failure = _safe_failure(failure_classification) if overall in {"failed", "cancelled"} else None
    change_summary: dict[str, Any] | None = None
    safe_reason: str | None = None
    if revision is not None:
        try:
            parsed_summary = json.loads(revision.change_summary_json)
            if isinstance(parsed_summary, dict) and sanitize_sensitive_text(
                json.dumps(parsed_summary, ensure_ascii=False, sort_keys=True)
            ) == json.dumps(parsed_summary, ensure_ascii=False, sort_keys=True):
                change_summary = parsed_summary
        except (TypeError, ValueError):
            change_summary = None
        if sanitize_sensitive_text(revision.reason) == revision.reason:
            safe_reason = revision.reason
        else:
            safe_reason = "A revised plan was requested."
    return {
        "root_task_id": root.id,
        "plan_fingerprint": approval.plan_fingerprint,
        "approval_status": approval.status,
        "orchestration_status": overall,
        "current_subtask_id": current,
        "safe_failure_explanation": safe_failure,
        "revision_number": revision.revision_number if revision is not None else None,
        "parent_task_id": revision.parent_task_id if revision is not None else None,
        "replan_reason": safe_reason,
        "change_summary": change_summary,
        "tasks": item_rows,
    }
