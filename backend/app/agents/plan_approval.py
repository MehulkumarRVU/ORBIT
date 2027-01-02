from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any, Literal
from uuid import uuid4

from sqlalchemy import select, text, update
from sqlalchemy.orm import Session

from app.agents.registry import (
    KNOWN_CAPABILITIES,
    AgentDefinition,
    AgentRegistry,
    EffectiveAgentPermissions,
    PrivacyCeiling,
    definition_fingerprint,
    intersect_agent_permissions,
)
from app.agents.routing import route_agent
from app.models.entities import (
    AgentDelegation,
    AgentDelegationRequest,
    AgentExecution,
    AgentExecutionCheckpoint,
    AgentPlanApproval,
    AgentPlanEvent,
    AgentPlanRevision,
    AgentTask,
    BackgroundJob,
    BackgroundJobEvent,
)
from app.security.authority import SecurityAuthority
from app.security.zones import sanitize_sensitive_text


PLAN_APPROVAL_TTL = timedelta(hours=1)
PlanDecision = Literal["approve", "reject", "revoke"]


class PlanApprovalError(PermissionError):
    """A safe rejection of a stale, unauthorized, or invalid decomposition decision."""


@dataclass(frozen=True, slots=True)
class DecompositionSnapshot:
    plan: dict[str, Any]
    root_definition: AgentDefinition
    root_permissions: EffectiveAgentPermissions
    children: tuple[tuple[str, int, str], ...]


def _plan_body(plan: dict[str, Any]) -> dict[str, Any]:
    return {key: value for key, value in plan.items() if key != "plan_fingerprint"}


def _fingerprint(plan: dict[str, Any]) -> str:
    canonical = json.dumps(_plan_body(plan), ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _read_bound_plan(task: AgentTask, *, owner_id: str, expected_fingerprint: str) -> dict[str, Any]:
    if task.owner_id != owner_id or task.decomposition_status == "not_required":
        raise PlanApprovalError("Decomposition plan is unavailable for this owner or task.")
    if task.decomposition_fingerprint != expected_fingerprint:
        raise PlanApprovalError("Decomposition plan fingerprint is stale or mismatched.")
    try:
        plan = json.loads(task.decomposition_json)
    except (TypeError, ValueError) as exc:
        raise PlanApprovalError("Persisted decomposition plan is malformed.") from exc
    if (
        not isinstance(plan, dict)
        or plan.get("schema_version") != 1
        or plan.get("owner_id") != owner_id
        or plan.get("root_task_id") != task.id
        or plan.get("plan_fingerprint") != expected_fingerprint
        or _fingerprint(plan) != expected_fingerprint
    ):
        raise PlanApprovalError("Persisted decomposition plan identity or fingerprint is inconsistent.")
    return plan


def _validate_revision_lineage(
    db: Session,
    task: AgentTask,
    *,
    owner_id: str,
    expected_fingerprint: str,
    revision: dict[str, Any],
    registry: AgentRegistry,
) -> AgentPlanRevision:
    required_keys = {
        "parent_task_id",
        "parent_plan_fingerprint",
        "parent_objective_fingerprint",
        "revision_number",
        "verified_result_manifest_fingerprint",
        "revision_context_fingerprint",
    }
    if (
        set(revision) != required_keys
        or not isinstance(revision.get("parent_task_id"), str)
        or not isinstance(revision.get("parent_plan_fingerprint"), str)
        or not isinstance(revision.get("parent_objective_fingerprint"), str)
        or not isinstance(revision.get("verified_result_manifest_fingerprint"), str)
        or not isinstance(revision.get("revision_context_fingerprint"), str)
        or type(revision.get("revision_number")) is not int
        or revision["revision_number"] < 1
    ):
        raise PlanApprovalError("Plan revision lineage is malformed.")
    revision_row = db.scalar(select(AgentPlanRevision).where(
        AgentPlanRevision.owner_id == owner_id,
        AgentPlanRevision.revision_task_id == task.id,
    ))
    if revision_row is None:
        raise PlanApprovalError("Plan revision lineage is unavailable.")
    parent_task = db.scalar(select(AgentTask).where(
        AgentTask.id == revision_row.parent_task_id,
        AgentTask.owner_id == owner_id,
    ))
    parent_approval = db.get(AgentPlanApproval, revision_row.parent_approval_id)
    if (
        parent_task is None
        or parent_approval is None
        or revision_row.status not in {
            "proposed", "approved", "admitted", "completed", "failed", "cancelled",
        }
        or revision_row.parent_task_id != revision["parent_task_id"]
        or revision_row.parent_objective_fingerprint != revision["parent_objective_fingerprint"]
        or revision_row.parent_plan_fingerprint != revision["parent_plan_fingerprint"]
        or revision_row.revision_number != revision["revision_number"]
        or revision_row.plan_fingerprint != expected_fingerprint
        or revision_row.verified_result_manifest_fingerprint
        != revision["verified_result_manifest_fingerprint"]
        or revision_row.revision_context_fingerprint != revision["revision_context_fingerprint"]
        or hashlib.sha256(task.objective.encode("utf-8")).hexdigest()
        != revision_row.revision_context_fingerprint
        or revision_row.deadline_at <= datetime.now(timezone.utc)
        or parent_task.decomposition_status != "approved"
        or parent_task.decomposition_fingerprint != revision_row.parent_plan_fingerprint
        or hashlib.sha256(parent_task.objective.encode("utf-8")).hexdigest()
        != revision_row.parent_objective_fingerprint
        or parent_task.status not in {"failed", "cancelled"}
        or parent_approval.owner_id != owner_id
        or parent_approval.root_task_id != parent_task.id
        or parent_approval.plan_fingerprint != revision_row.parent_plan_fingerprint
        or parent_approval.binding_sha256 != revision_row.parent_plan_fingerprint
        or parent_approval.status != "approved"
        or parent_approval.admission_request_id is None
    ):
        raise PlanApprovalError("Plan revision lineage or execution deadline is stale.")

    parent_plan = _read_bound_plan(
        parent_task,
        owner_id=owner_id,
        expected_fingerprint=revision_row.parent_plan_fingerprint,
    )
    previous_revision = db.scalar(select(AgentPlanRevision).where(
        AgentPlanRevision.owner_id == owner_id,
        AgentPlanRevision.revision_task_id == parent_task.id,
    ))
    if previous_revision is None:
        if revision_row.chain_root_task_id != parent_task.id:
            raise PlanApprovalError("Plan revision parent chain is inconsistent.")
    elif (
        previous_revision.chain_root_task_id != revision_row.chain_root_task_id
        or previous_revision.revision_number >= revision_row.revision_number
        or previous_revision.deadline_at != revision_row.deadline_at
    ):
        raise PlanApprovalError("Plan revision parent chain is inconsistent.")

    try:
        manifest = json.loads(revision_row.verified_result_manifest_json)
    except (TypeError, ValueError) as exc:
        raise PlanApprovalError("Verified result provenance manifest is malformed.") from exc
    manifest_json = json.dumps(manifest, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    if (
        not isinstance(manifest, list)
        or hashlib.sha256(manifest_json.encode("utf-8")).hexdigest()
        != revision_row.verified_result_manifest_fingerprint
    ):
        raise PlanApprovalError("Verified result provenance manifest changed.")
    parent_items = parent_plan.get("tasks")
    request = db.get(AgentDelegationRequest, parent_approval.admission_request_id)
    if (
        not isinstance(parent_items, list)
        or request is None
        or request.owner_id != owner_id
        or request.parent_task_id != parent_task.id
        or request.status != "admitted"
    ):
        raise PlanApprovalError("Revision source admission is unavailable.")
    item_by_id = {
        item.get("id"): (index, item)
        for index, item in enumerate(parent_items)
        if isinstance(item, dict) and isinstance(item.get("id"), str)
    }
    seen_ordinals: set[int] = set()
    from app.agents.delegation import _steps_digest
    from app.agents.parent_resumption import _child_result_payload

    completed_plan_task_ids: set[str] = set()

    for result in manifest:
        if (
            not isinstance(result, dict)
            or set(result) != {
                "plan_task_id", "source_task_id", "execution_id", "agent_id",
                "registry_version", "definition_fingerprint", "result_payload_digest",
            }
            or not isinstance(result.get("plan_task_id"), str)
            or not isinstance(result.get("source_task_id"), str)
            or not isinstance(result.get("execution_id"), str)
            or not isinstance(result.get("agent_id"), str)
            or type(result.get("registry_version")) is not int
            or not isinstance(result.get("definition_fingerprint"), str)
            or not isinstance(result.get("result_payload_digest"), str)
        ):
            raise PlanApprovalError("Verified result provenance entry is malformed.")
        mapped = item_by_id.get(result["plan_task_id"])
        if mapped is None:
            raise PlanApprovalError("Verified result references an unknown source task.")
        ordinal, item = mapped
        if ordinal in seen_ordinals:
            raise PlanApprovalError("Verified result provenance repeats a source task.")
        seen_ordinals.add(ordinal)
        edge = db.scalar(select(AgentDelegation).where(
            AgentDelegation.owner_id == owner_id,
            AgentDelegation.request_id == request.id,
            AgentDelegation.child_ordinal == ordinal,
        ))
        assigned = item.get("assigned_agent")
        dependencies = item.get("depends_on")
        if (
            edge is None
            or not isinstance(assigned, dict)
            or not isinstance(dependencies, list)
            or not all(isinstance(value, str) for value in dependencies)
            or not set(dependencies).issubset(completed_plan_task_ids)
        ):
            raise PlanApprovalError("Verified result delegation lineage is unavailable.")
        child = db.scalar(select(AgentTask).where(
            AgentTask.owner_id == owner_id,
            AgentTask.id == result["source_task_id"],
        ))
        job = db.scalar(select(BackgroundJob).where(
            BackgroundJob.owner_id == owner_id,
            BackgroundJob.id == edge.child_job_id,
        ))
        execution = db.scalar(select(AgentExecution).where(
            AgentExecution.owner_id == owner_id,
            AgentExecution.id == result["execution_id"],
        ))
        if child is None or job is None or execution is None:
            raise PlanApprovalError("Verified result task, job, or execution is missing.")
        checkpoint = db.scalar(select(AgentExecutionCheckpoint).where(
            AgentExecutionCheckpoint.owner_id == owner_id,
            AgentExecutionCheckpoint.job_id == job.id,
            AgentExecutionCheckpoint.task_id == child.id,
            AgentExecutionCheckpoint.execution_id == execution.id,
            AgentExecutionCheckpoint.version == execution.checkpoint_version,
        ))
        if (
            edge.child_task_id != child.id
            or edge.child_execution_id != execution.id
            or edge.child_agent_id != result["agent_id"]
            or edge.definition_version != result["registry_version"]
            or edge.definition_fingerprint != result["definition_fingerprint"]
            or edge.child_agent_id != assigned.get("agent_id")
            or edge.definition_version != assigned.get("registry_version")
            or child.objective != item.get("description")
            or child.last_execution_id != execution.id
            or child.agent_id != edge.child_agent_id
            or child.registry_version != edge.definition_version
            or execution.task_id != child.id
            or execution.job_id != job.id
            or execution.status != "succeeded"
            or execution.ownership_generation != job.ownership_generation
            or job.resource_key != child.id
            or job.job_type != "delegated_agent_task_execution"
            or job.state != "succeeded"
            or child.status != "completed"
            or checkpoint is None
            or checkpoint.phase != "terminal"
            or checkpoint.version != execution.checkpoint_version
            or checkpoint.ownership_generation != job.ownership_generation
            or checkpoint.reservation_generation != child.execution_generation
            or checkpoint.task_steps_sha256 != _steps_digest(child.steps_json or "[]")
        ):
            raise PlanApprovalError("Verified result provenance no longer matches persisted execution.")
        payload = _child_result_payload(child)
        if (
            hashlib.sha256(payload.encode("utf-8")).hexdigest() != result["result_payload_digest"]
            or sanitize_sensitive_text(payload) != payload
        ):
            raise PlanApprovalError("Verified result content changed after revision proposal.")
        try:
            pinned_definition = registry.resolve(edge.child_agent_id, edge.definition_version)
            current_definition = registry.resolve(edge.child_agent_id)
        except (LookupError, PermissionError) as exc:
            raise PlanApprovalError("A verified result agent is no longer registered.") from exc
        if (
            definition_fingerprint(pinned_definition) != edge.definition_fingerprint
            or current_definition.version != edge.definition_version
        ):
            raise PlanApprovalError("A verified result agent registry pin is stale.")
        completed_plan_task_ids.add(str(item["id"]))
    return revision_row


def validate_decomposition_snapshot(
    db: Session,
    task: AgentTask,
    *,
    owner_id: str,
    expected_fingerprint: str,
    registry: AgentRegistry,
    require_delegation_policy: bool = True,
) -> DecompositionSnapshot:
    plan = _read_bound_plan(task, owner_id=owner_id, expected_fingerprint=expected_fingerprint)
    if task.privacy_ceiling not in {"local_only", "cloud_allowed"}:
        raise PlanApprovalError("Root task privacy ceiling is missing or invalid.")
    root_identity = plan.get("root_agent")
    if not isinstance(root_identity, dict):
        raise PlanApprovalError("Decomposition root agent identity is missing.")
    try:
        root_definition = registry.resolve(str(task.agent_id), task.registry_version)
        current_root = registry.resolve(str(task.agent_id))
    except (LookupError, PermissionError) as exc:
        raise PlanApprovalError("Root agent definition is no longer enabled or registered.") from exc
    root_fingerprint = definition_fingerprint(root_definition)
    if (
        current_root.version != task.registry_version
        or root_fingerprint != task.definition_fingerprint
        or root_identity.get("agent_id") != task.agent_id
        or root_identity.get("registry_version") != task.registry_version
        or root_identity.get("definition_fingerprint") != root_fingerprint
        or root_identity.get("privacy_ceiling") != task.privacy_ceiling
        or plan.get("execution_policy") != "sequential_topological_order"
    ):
        raise PlanApprovalError("Root registry identity, privacy, or execution policy changed.")
    root_permissions = intersect_agent_permissions(
        KNOWN_CAPABILITIES, "auto", root_definition, parent_privacy_ceiling=task.privacy_ceiling
    )
    if require_delegation_policy and root_definition.delegation_policy_version != 1:
        raise PlanApprovalError("Root agent has no explicit delegation policy for this plan.")

    revision = plan.get("revision")
    minimum_tasks = 2
    if revision is not None:
        if not isinstance(revision, dict):
            raise PlanApprovalError("Plan revision lineage is malformed.")
        _validate_revision_lineage(
            db,
            task,
            owner_id=owner_id,
            expected_fingerprint=expected_fingerprint,
            revision=revision,
            registry=registry,
        )
        minimum_tasks = 1

    raw_items = plan.get("tasks")
    if not isinstance(raw_items, list) or not minimum_tasks <= len(raw_items) <= 3:
        raise PlanApprovalError(
            f"Plan must contain between {minimum_tasks} and three bounded tasks."
        )
    children: list[tuple[str, int, str]] = []
    seen_ids: set[str] = set()
    for index, item in enumerate(raw_items):
        if not isinstance(item, dict) or item.get("execution_order") != index + 1:
            raise PlanApprovalError("Plan task order is malformed or nonsequential.")
        task_id = item.get("id")
        dependencies = item.get("depends_on")
        assigned = item.get("assigned_agent")
        required = item.get("required_capabilities")
        task_type = item.get("task_type")
        description = item.get("description")
        if (
            not isinstance(task_id, str)
            or task_id in seen_ids
            or not isinstance(description, str)
            or sanitize_sensitive_text(description) != description
            or not isinstance(dependencies, list)
            or not isinstance(assigned, dict)
            or not isinstance(required, list)
            or not all(isinstance(value, str) for value in required)
        ):
            raise PlanApprovalError("Plan task identity, content, or assignment is malformed.")
        if index == 0 and dependencies:
            raise PlanApprovalError("The first sequential task cannot have dependencies.")
        if index > 0 and (not dependencies or dependencies[-1] != raw_items[index - 1].get("id")):
            raise PlanApprovalError("Plan dependencies do not enforce sequential execution order.")
        if any(dependency not in seen_ids for dependency in dependencies):
            raise PlanApprovalError("Plan task dependency is unknown, circular, or out of order.")
        seen_ids.add(task_id)
        agent_id = assigned.get("agent_id")
        version = assigned.get("registry_version")
        if not isinstance(agent_id, str) or type(version) is not int:
            raise PlanApprovalError("Plan agent identity is malformed.")
        try:
            decision = route_agent(
                db,
                registry,
                objective=description,
                requested_agent_id=agent_id,
                task_type=task_type,
                required_capabilities=tuple(required),
                privacy_ceiling=root_permissions.privacy_ceiling,
                parent_capabilities=root_permissions.capabilities,
                parent_provider_preference=root_permissions.provider_preference,
            )
        except (LookupError, PermissionError, TypeError) as exc:
            raise PlanApprovalError(f"Subtask agent is no longer safely routable: {exc}") from exc
        if (
            decision.definition.version != version
            or decision.fingerprint != assigned.get("definition_fingerprint")
            or sorted(decision.permissions.capabilities) != assigned.get("effective_capabilities")
            or sorted(decision.permissions.allowed_tool_categories) != assigned.get("allowed_tool_categories")
            or decision.permissions.provider_preference != assigned.get("provider_preference")
            or decision.permissions.privacy_ceiling != assigned.get("privacy_ceiling")
            or decision.permissions.privacy_ceiling != root_permissions.privacy_ceiling
            or (require_delegation_policy and agent_id not in root_definition.allowed_child_agent_ids)
        ):
            raise PlanApprovalError("Subtask registry, permission, privacy, or parent allowlist snapshot changed.")
        children.append((agent_id, version, description))
    return DecompositionSnapshot(plan, root_definition, root_permissions, tuple(children))


def append_plan_event(
    db: Session,
    approval: AgentPlanApproval,
    event_type: str,
    *,
    detail: dict[str, Any] | None = None,
) -> AgentPlanEvent:
    safe_detail = detail or {}
    detail_json = json.dumps(safe_detail, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    if sanitize_sensitive_text(detail_json) != detail_json:
        detail_json = json.dumps({"redacted": True}, separators=(",", ":"))
    event = AgentPlanEvent(
        approval_id=approval.id,
        owner_id=approval.owner_id,
        root_task_id=approval.root_task_id,
        plan_fingerprint=approval.plan_fingerprint,
        event_type=event_type,
        detail_json=detail_json,
    )
    db.add(event)
    return event


def expire_plan_approval_if_due(db: Session, *, approval_id: str, owner_id: str) -> bool:
    """Persist expiry after an admission transaction has rolled back safely."""
    if db.get_bind().dialect.name == "sqlite":
        if db.in_transaction():
            db.commit()
        db.connection().exec_driver_sql("BEGIN IMMEDIATE")
    try:
        approval = db.scalar(select(AgentPlanApproval).where(
            AgentPlanApproval.id == approval_id,
            AgentPlanApproval.owner_id == owner_id,
        ).execution_options(populate_existing=True))
        if (
            approval is None or approval.status not in {"proposed", "approved"}
            or approval.admission_request_id is not None
            or approval.expires_at > datetime.now(timezone.utc)
        ):
            db.rollback()
            return False
        task = db.scalar(select(AgentTask).where(
            AgentTask.id == approval.root_task_id,
            AgentTask.owner_id == owner_id,
            AgentTask.decomposition_status == approval.status,
            AgentTask.decomposition_fingerprint == approval.plan_fingerprint,
        ).execution_options(populate_existing=True))
        if task is None:
            db.rollback()
            return False
        now = datetime.now(timezone.utc)
        changed = db.execute(update(AgentPlanApproval).where(
            AgentPlanApproval.id == approval.id,
            AgentPlanApproval.owner_id == owner_id,
            AgentPlanApproval.status == approval.status,
            AgentPlanApproval.admission_request_id.is_(None),
            AgentPlanApproval.expires_at <= now,
        ).values(status="expired", decided_at=now))
        task_changed = db.execute(update(AgentTask).where(
            AgentTask.id == task.id,
            AgentTask.owner_id == owner_id,
            AgentTask.decomposition_status == approval.status,
            AgentTask.decomposition_fingerprint == approval.plan_fingerprint,
        ).values(decomposition_status="expired", updated_at=now))
        if changed.rowcount != 1 or task_changed.rowcount != 1:
            db.rollback()
            return False
        db.expire(approval)
        current = db.get(AgentPlanApproval, approval.id, populate_existing=True)
        assert current is not None
        revision = db.scalar(select(AgentPlanRevision).where(
            AgentPlanRevision.owner_id == owner_id,
            AgentPlanRevision.revision_task_id == task.id,
        ))
        if revision is not None:
            revision.status = "expired"
        append_plan_event(db, current, "expired", detail={"reason": "approval_ttl_elapsed"})
        db.commit()
        return True
    except Exception:
        if db.in_transaction():
            db.rollback()
        raise


def persist_proposed_plan_approval(db: Session, task: AgentTask) -> AgentPlanApproval:
    now = datetime.now(timezone.utc)
    plan = _read_bound_plan(task, owner_id=task.owner_id, expected_fingerprint=task.decomposition_fingerprint)
    if task.decomposition_status != "proposed":
        raise PlanApprovalError("A new decomposition approval must begin in proposed state.")
    approval = AgentPlanApproval(
        id=str(uuid4()),
        owner_id=task.owner_id,
        root_task_id=task.id,
        plan_fingerprint=task.decomposition_fingerprint,
        binding_sha256=_fingerprint(plan),
        status="proposed",
        expires_at=now + PLAN_APPROVAL_TTL,
        created_at=now,
    )
    db.add(approval)
    db.flush()
    append_plan_event(db, approval, "proposed", detail={"task_count": len(plan.get("tasks", []))})
    return approval


def decide_decomposition_plan(
    db: Session,
    *,
    task_id: str,
    owner_id: str,
    plan_fingerprint: str,
    decision: PlanDecision,
    registry: AgentRegistry,
) -> AgentPlanApproval:
    if decision not in {"approve", "reject", "revoke"}:
        raise PlanApprovalError("Unsupported plan decision.")
    if db.get_bind().dialect.name == "sqlite":
        if db.in_transaction():
            db.commit()
        db.connection().exec_driver_sql("BEGIN IMMEDIATE")
    try:
        task = db.scalar(select(AgentTask).where(
            AgentTask.id == task_id,
            AgentTask.owner_id == owner_id,
        ).execution_options(populate_existing=True))
        approval = db.scalar(select(AgentPlanApproval).where(
            AgentPlanApproval.root_task_id == task_id,
            AgentPlanApproval.owner_id == owner_id,
        ).execution_options(populate_existing=True))
        if task is None or approval is None:
            raise PlanApprovalError("Plan approval is unavailable for this owner.")
        _read_bound_plan(task, owner_id=owner_id, expected_fingerprint=plan_fingerprint)
        if approval.plan_fingerprint != plan_fingerprint or approval.binding_sha256 != plan_fingerprint:
            raise PlanApprovalError("Approval is not bound to this exact plan fingerprint.")
        now = datetime.now(timezone.utc)
        if approval.status in {"proposed", "approved"} and approval.expires_at <= now:
            if approval.admission_request_id is not None:
                raise PlanApprovalError("An admitted plan cannot expire or be rewritten.")
            approval.status = "expired"
            approval.decided_at = now
            task.decomposition_status = "expired"
            revision = db.scalar(select(AgentPlanRevision).where(
                AgentPlanRevision.owner_id == owner_id,
                AgentPlanRevision.revision_task_id == task.id,
            ))
            if revision is not None:
                revision.status = "expired"
            append_plan_event(db, approval, "expired", detail={"reason": "approval_ttl_elapsed"})
            db.commit()
            raise PlanApprovalError("Plan approval expired; regenerate the plan before admission.")

        target = {"approve": "approved", "reject": "rejected", "revoke": "revoked"}[decision]
        if approval.status == target and task.decomposition_status == target:
            db.commit()
            return approval
        if approval.status == "proposed" and decision in {"approve", "reject"}:
            validate_decomposition_snapshot(
                db, task, owner_id=owner_id, expected_fingerprint=plan_fingerprint,
                registry=registry, require_delegation_policy=(decision == "approve"),
            )
        elif not (approval.status == "approved" and decision == "revoke"):
            raise PlanApprovalError("Plan approval lifecycle does not permit this decision.")
        if decision == "revoke" and approval.admission_request_id is not None:
            raise PlanApprovalError("An admitted plan cannot be revoked; cancel its jobs through the existing owner path.")

        security = SecurityAuthority(db).authorize(
            "agent_runtime",
            resource_summary="decomposition_plan_decision",
            payload={"task_id": task_id, "plan_fingerprint": plan_fingerprint, "decision": decision},
            allow_daily_policy=False,
        )
        if not security.allowed:
            raise PlanApprovalError("SecurityAuthority denied the plan decision.")
        expected = approval.status
        changed = db.execute(update(AgentPlanApproval).where(
            AgentPlanApproval.id == approval.id,
            AgentPlanApproval.owner_id == owner_id,
            AgentPlanApproval.plan_fingerprint == plan_fingerprint,
            AgentPlanApproval.status == expected,
            AgentPlanApproval.admission_request_id.is_(None),
        ).values(status=target, decided_at=now))
        task_changed = db.execute(update(AgentTask).where(
            AgentTask.id == task_id,
            AgentTask.owner_id == owner_id,
            AgentTask.decomposition_status == expected,
            AgentTask.decomposition_fingerprint == plan_fingerprint,
        ).values(decomposition_status=target, updated_at=now))
        if changed.rowcount != 1 or task_changed.rowcount != 1:
            # A concurrent identical decision may have committed between the
            # initial read and CAS on SQLite. Accept only that exact terminal
            # snapshot; a conflicting decision or partial pair still fails.
            db.expire_all()
            latest_approval = db.scalar(select(AgentPlanApproval).where(
                AgentPlanApproval.id == approval.id,
                AgentPlanApproval.owner_id == owner_id,
            ).execution_options(populate_existing=True))
            latest_task = db.scalar(select(AgentTask).where(
                AgentTask.id == task_id,
                AgentTask.owner_id == owner_id,
            ).execution_options(populate_existing=True))
            if (
                latest_approval is not None and latest_task is not None
                and latest_approval.status == target
                and latest_task.decomposition_status == target
                and latest_approval.plan_fingerprint == plan_fingerprint
                and latest_approval.binding_sha256 == plan_fingerprint
            ):
                db.commit()
                return latest_approval
            raise PlanApprovalError("Plan decision lost its compare-and-set ownership check.")
        db.expire(approval)
        approval = db.get(AgentPlanApproval, approval.id, populate_existing=True)
        assert approval is not None
        revision = db.scalar(select(AgentPlanRevision).where(
            AgentPlanRevision.owner_id == owner_id,
            AgentPlanRevision.revision_task_id == task.id,
        ))
        if revision is not None:
            revision.status = target
        if decision == "revoke":
            queued_jobs = list(db.scalars(select(BackgroundJob).where(
                BackgroundJob.owner_id == owner_id,
                BackgroundJob.job_type == "agent_task_execution",
                BackgroundJob.resource_key == task_id,
                BackgroundJob.state.in_(("queued", "retry_wait")),
            )).all())
            for job in queued_jobs:
                job.state = "cancelled"
                job.cancellation_requested_at = now
                job.updated_at = now
                job.completed_at = now
                job.worker_token = None
                job.lease_expires_at = None
                job.next_retry_at = None
                job.error_classification = "plan_revoked"
                job.error_summary = "Approved decomposition was revoked before execution."
                db.add(BackgroundJobEvent(
                    job_id=job.id, owner_id=owner_id, event_type="plan_revoked",
                    detail="Approved decomposition was revoked before execution.",
                ))
            db.execute(update(BackgroundJob).where(
                BackgroundJob.owner_id == owner_id,
                BackgroundJob.job_type == "agent_task_execution",
                BackgroundJob.resource_key == task_id,
                BackgroundJob.state == "running",
                BackgroundJob.cancellation_requested_at.is_(None),
            ).values(cancellation_requested_at=now, updated_at=now))
            if task.status in {"planned", "awaiting_approval"}:
                task.status = "cancelled"
                task.updated_at = now
        append_plan_event(db, approval, target, detail={"decision": decision})
        db.commit()
        return approval
    except Exception:
        if db.in_transaction():
            db.rollback()
        raise


def validate_approved_plan_for_admission(
    db: Session,
    *,
    task: AgentTask,
    owner_id: str,
    approval_id: str,
    plan_fingerprint: str,
    expected_request_id: str | None,
    registry: AgentRegistry,
) -> DecompositionSnapshot:
    approval = db.get(AgentPlanApproval, approval_id)
    if (
        approval is None
        or approval.owner_id != owner_id
        or approval.root_task_id != task.id
        or approval.plan_fingerprint != plan_fingerprint
        or approval.binding_sha256 != plan_fingerprint
        or approval.status != "approved"
        or approval.expires_at <= datetime.now(timezone.utc)
        or task.decomposition_status != "approved"
        or task.decomposition_fingerprint != plan_fingerprint
    ):
        raise PlanApprovalError("Persisted approved plan is missing, expired, revoked, or mismatched.")
    if approval.admission_request_id != expected_request_id:
        raise PlanApprovalError("Approved plan is already bound to another admission request.")
    snapshot = validate_decomposition_snapshot(
        db, task, owner_id=owner_id, expected_fingerprint=plan_fingerprint,
        registry=registry, require_delegation_policy=True,
    )
    return snapshot


def mark_plan_admitted(
    db: Session,
    *,
    approval_id: str,
    owner_id: str,
    plan_fingerprint: str,
    request_id: str,
) -> None:
    approval = db.get(AgentPlanApproval, approval_id)
    if approval is None:
        raise PlanApprovalError("Plan approval disappeared during admission.")
    if approval.admission_request_id == request_id:
        return
    changed = db.execute(update(AgentPlanApproval).where(
        AgentPlanApproval.id == approval_id,
        AgentPlanApproval.owner_id == owner_id,
        AgentPlanApproval.plan_fingerprint == plan_fingerprint,
        AgentPlanApproval.status == "approved",
        AgentPlanApproval.admission_request_id.is_(None),
        AgentPlanApproval.expires_at > datetime.now(timezone.utc),
    ).values(admission_request_id=request_id))
    if changed.rowcount != 1:
        raise PlanApprovalError("Plan admission lost approval ownership or expiry compare-and-set.")
    db.expire(approval)
    current = db.get(AgentPlanApproval, approval_id, populate_existing=True)
    assert current is not None
    append_plan_event(db, current, "admitted", detail={"request_id": request_id})
    append_plan_event(db, current, "orchestration_started", detail={"request_id": request_id})
    revision = db.scalar(select(AgentPlanRevision).where(
        AgentPlanRevision.owner_id == owner_id,
        AgentPlanRevision.revision_task_id == current.root_task_id,
    ))
    if revision is not None:
        if revision.deadline_at <= datetime.now(timezone.utc):
            raise PlanApprovalError("Plan revision execution deadline has elapsed.")
        revision.status = "admitted"
