from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any, Literal
from uuid import uuid4

from sqlalchemy import func, select, text
from sqlalchemy.orm import Session

from app.agents.plan_execution import PlanExecutionError
from app.agents.plan_approval import PlanApprovalError, _read_bound_plan
from app.agents.registry import (
    KNOWN_CAPABILITIES,
    AgentRegistry,
    definition_fingerprint,
    get_agent_registry,
    intersect_agent_permissions,
)
from app.agents.replanning import PlanReplanningError, propose_decomposition_revision
from app.agents.routing import AgentRoutingError, route_agent
from app.core.config import get_settings
from app.intelligence.router import IntelligenceRouter
from app.jobs.service import utcnow
from app.models.entities import (
    AgentDelegation,
    AgentDelegationRequest,
    AgentExecution,
    AgentExecutionCheckpoint,
    AgentFailureRecovery,
    AgentFailureRecoveryEvent,
    AgentPlanApproval,
    AgentPlanRevision,
    AgentTask,
    BackgroundJob,
)
from app.security.authority import SecurityAuthority
from app.security.emergency_stop import ensure_control_state


RecoveryDecision = Literal["approve", "reject"]
RecoveryAction = Literal[
    "retry", "replacement_agent", "corrective_task", "replan", "human_intervention",
]

MAX_RECOVERY_CYCLES = 3
RECOVERY_TTL = timedelta(hours=1)
_ACTIONS_REQUIRING_APPROVAL = {"replacement_agent", "corrective_task", "replan"}
_UNCERTAIN_MARKERS = ("uncertain", "side_effect", "dispatching")
_DEPENDENCY_MARKERS = ("dependency", "dependent", "prerequisite")
_POLICY_MARKERS = (
    "permission", "policy", "approval", "capability", "authorization", "denied",
    "blocked", "registry", "stale", "revalidation", "integrity", "unauthorized",
)
_PROVIDER_MARKERS = ("provider", "model_unavailable", "ollama", "cloud_unavailable", "inference")
_EXPIRY_MARKERS = (
    "lease_expired", "claim_expired", "execution_timeout", "expired_claim", "timed_out",
    "fence_lost", "ownership_lost",
)


class AgentRecoveryError(PermissionError):
    """A safe rejection of an invalid, stale, or unauthorized recovery operation."""


@dataclass(frozen=True, slots=True)
class _FailureSnapshot:
    task: AgentTask
    plan_root: AgentTask | None
    source_task: AgentTask
    job: BackgroundJob
    execution: AgentExecution | None
    checkpoint: AgentExecutionCheckpoint | None
    classification: str
    fingerprint: str
    evidence: dict[str, Any]
    options: list[dict[str, Any]]
    replacement_agents: list[dict[str, Any]]
    recommended_action: str
    source_plan_fingerprint: str
    source_registry_current: bool


def _canonical_json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def _digest(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def _begin_immediate(db: Session) -> None:
    if db.get_bind().dialect.name == "sqlite":
        ensure_control_state(db)
        if db.in_transaction():
            db.commit()
        db.connection().exec_driver_sql("BEGIN IMMEDIATE")


def _event(
    db: Session,
    recovery: AgentFailureRecovery,
    event_type: str,
    detail: dict[str, Any],
) -> None:
    db.add(AgentFailureRecoveryEvent(
        id=str(uuid4()),
        recovery_id=recovery.id,
        owner_id=recovery.owner_id,
        event_type=event_type,
        detail_json=_canonical_json(detail),
    ))


def _classify(
    *,
    job: BackgroundJob,
    execution: AgentExecution | None,
    checkpoint: AgentExecutionCheckpoint | None,
    registry_current: bool,
) -> str:
    value = " ".join((
        job.error_classification or "",
        execution.error_classification if execution is not None else "",
    )).casefold()
    if (
        checkpoint is not None and checkpoint.phase == "dispatching"
    ) or any(marker in value for marker in _UNCERTAIN_MARKERS):
        return "uncertain_external_side_effect"
    if any(marker in value for marker in _DEPENDENCY_MARKERS):
        return "dependency_failure"
    if not registry_current or any(marker in value for marker in _POLICY_MARKERS):
        return "permission_policy_rejection"
    if job.state == "cancelled" or "cancelled" in value or "canceled" in value:
        return "cancellation"
    if any(marker in value for marker in _PROVIDER_MARKERS):
        return "agent_provider_unavailability"
    if any(marker in value for marker in _EXPIRY_MARKERS):
        return "expired_execution_or_claim"
    return "recoverable_application_failure"


def _load_execution(
    db: Session,
    task: AgentTask,
    job: BackgroundJob,
    *,
    owner_id: str,
) -> tuple[AgentExecution | None, AgentExecutionCheckpoint | None]:
    execution = None
    if task.last_execution_id:
        execution = db.scalar(select(AgentExecution).where(
            AgentExecution.id == task.last_execution_id,
            AgentExecution.owner_id == owner_id,
            AgentExecution.task_id == task.id,
        ))
        if execution is None or execution.job_id != job.id:
            raise AgentRecoveryError("Persisted task execution identity is inconsistent.")
    if execution is None:
        return None, None
    checkpoint = db.scalar(select(AgentExecutionCheckpoint).where(
        AgentExecutionCheckpoint.owner_id == owner_id,
        AgentExecutionCheckpoint.job_id == job.id,
        AgentExecutionCheckpoint.task_id == task.id,
        AgentExecutionCheckpoint.execution_id == execution.id,
        AgentExecutionCheckpoint.version == execution.checkpoint_version,
    ))
    return execution, checkpoint


def _job_for_task(db: Session, task: AgentTask, *, owner_id: str) -> BackgroundJob | None:
    if task.last_execution_id:
        execution = db.scalar(select(AgentExecution).where(
            AgentExecution.id == task.last_execution_id,
            AgentExecution.owner_id == owner_id,
            AgentExecution.task_id == task.id,
        ))
        if execution is not None and execution.job_id:
            return db.scalar(select(BackgroundJob).where(
                BackgroundJob.id == execution.job_id,
                BackgroundJob.owner_id == owner_id,
                BackgroundJob.resource_key == task.id,
                BackgroundJob.job_type.in_(("agent_task_execution", "delegated_agent_task_execution")),
            ))
    return db.scalar(select(BackgroundJob).where(
        BackgroundJob.owner_id == owner_id,
        BackgroundJob.resource_key == task.id,
        BackgroundJob.job_type.in_(("agent_task_execution", "delegated_agent_task_execution")),
    ).order_by(BackgroundJob.created_at.desc(), BackgroundJob.id.desc()))


def _definition_is_current(
    task: AgentTask,
    *,
    registry: AgentRegistry,
) -> bool:
    try:
        pinned = registry.resolve(task.agent_id, task.registry_version)
        current = registry.resolve(task.agent_id)
    except (LookupError, PermissionError):
        return False
    fingerprint = definition_fingerprint(pinned)
    return (
        pinned.version == current.version == task.registry_version
        and fingerprint == task.definition_fingerprint
    )


def _plan_root(
    db: Session,
    task: AgentTask,
    *,
    owner_id: str,
) -> AgentTask | None:
    if task.decomposition_status != "not_required":
        return task
    edge = db.scalar(select(AgentDelegation).where(
        AgentDelegation.owner_id == owner_id,
        AgentDelegation.child_task_id == task.id,
    ))
    if edge is None:
        return None
    request = db.scalar(select(AgentDelegationRequest).where(
        AgentDelegation.id == edge.request_id,
        AgentDelegation.owner_id == owner_id,
    ))
    if request is None:
        return None
    root = db.scalar(select(AgentTask).where(
        AgentTask.id == request.parent_task_id,
        AgentTask.owner_id == owner_id,
    ))
    return root if root is not None and root.decomposition_status != "not_required" else None


def _plan_failure_source(
    db: Session,
    root: AgentTask,
    *,
    owner_id: str,
) -> tuple[AgentTask, BackgroundJob] | None:
    approval = db.scalar(select(AgentPlanApproval).where(
        AgentPlanApproval.owner_id == owner_id,
        AgentPlanApproval.root_task_id == root.id,
    ))
    if approval is None or approval.admission_request_id is None:
        return None
    request = db.scalar(select(AgentDelegationRequest).where(
        AgentDelegationRequest.id == approval.admission_request_id,
        AgentDelegationRequest.owner_id == owner_id,
        AgentDelegationRequest.parent_task_id == root.id,
    ))
    if request is None:
        return None
    edges = list(db.scalars(select(AgentDelegation).where(
        AgentDelegation.owner_id == owner_id,
        AgentDelegation.request_id == request.id,
    ).order_by(AgentDelegation.child_ordinal)).all())
    failures: list[tuple[int, AgentTask, BackgroundJob]] = []
    for edge in edges:
        child = db.scalar(select(AgentTask).where(
            AgentTask.id == edge.child_task_id,
            AgentTask.owner_id == owner_id,
        ))
        job = db.scalar(select(BackgroundJob).where(
            BackgroundJob.id == edge.child_job_id,
            BackgroundJob.owner_id == owner_id,
        ))
        if child is None or job is None or job.state not in {"failed", "cancelled"}:
            continue
        failures.append((0 if job.state == "failed" else 1, child, job))
    if not failures:
        return None
    _, child, job = min(failures, key=lambda item: (item[0], item[2].created_at, item[2].id))
    return child, job


def _lineage_task_ids(db: Session, root: AgentTask, *, owner_id: str) -> set[str]:
    revision = db.scalar(select(AgentPlanRevision).where(
        AgentPlanRevision.owner_id == owner_id,
        AgentPlanRevision.revision_task_id == root.id,
    ))
    chain_root_id = revision.chain_root_task_id if revision is not None else root.id
    revisions = db.scalars(select(AgentPlanRevision.revision_task_id).where(
        AgentPlanRevision.owner_id == owner_id,
        AgentPlanRevision.chain_root_task_id == chain_root_id,
        AgentPlanRevision.revision_task_id.is_not(None),
    )).all()
    return {chain_root_id, *(str(value) for value in revisions)}


def _replacement_candidates(
    db: Session,
    task: AgentTask,
    *,
    registry: AgentRegistry,
    capability_ceiling: frozenset[str] | None = None,
    provider_preference: str | None = None,
) -> tuple[bool, list[dict[str, Any]]]:
    if not _definition_is_current(task, registry=registry):
        return False, []
    if task.privacy_ceiling not in {"local_only", "cloud_allowed"}:
        return False, []
    try:
        definition = registry.resolve(task.agent_id, task.registry_version)
        permissions = intersect_agent_permissions(
            KNOWN_CAPABILITIES,
            "auto",
            definition,
            parent_privacy_ceiling=task.privacy_ceiling,
        )
    except (LookupError, PermissionError):
        return False, []
    effective_capabilities = permissions.capabilities
    if capability_ceiling is not None:
        if not capability_ceiling <= KNOWN_CAPABILITIES:
            return False, []
        effective_capabilities &= capability_ceiling
    effective_provider_preference = provider_preference or permissions.provider_preference
    task_type = task.routing_task_type
    if task_type not in {"auto", "general", "coding", "research", "desktop"}:
        task_type = "auto"
    candidates: list[dict[str, Any]] = []
    for candidate in registry.list_current():
        if candidate.agent_id == task.agent_id:
            continue
        try:
            decision = route_agent(
                db,
                registry,
                objective=task.objective,
                requested_agent_id=candidate.agent_id,
                task_type=task_type,
                privacy_ceiling=task.privacy_ceiling,
                parent_capabilities=effective_capabilities,
                parent_provider_preference=effective_provider_preference,
            )
        except AgentRoutingError:
            continue
        candidates.append({
            "agent_id": decision.definition.agent_id,
            "registry_version": decision.definition.version,
            "definition_fingerprint": decision.fingerprint,
            "effective_capabilities": sorted(decision.permissions.capabilities),
            "privacy_ceiling": decision.permissions.privacy_ceiling,
            "explanation": "M3.1 verified this candidate against the failed task's existing capability and privacy ceilings.",
        })
    return True, candidates[:3]


def _option(action: str, available: bool, explanation: str) -> dict[str, Any]:
    return {
        "action": action,
        "available": available,
        "requires_approval": action in _ACTIONS_REQUIRING_APPROVAL,
        "explanation": explanation,
    }


def _failure_snapshot(
    db: Session,
    *,
    task_id: str,
    owner_id: str,
    registry: AgentRegistry,
    excluding_recovery_id: str | None = None,
) -> _FailureSnapshot:
    task = db.scalar(select(AgentTask).where(
        AgentTask.id == task_id,
        AgentTask.owner_id == owner_id,
    ))
    if task is None:
        raise LookupError("Agent task not found.")

    source_task = task
    job = _job_for_task(db, task, owner_id=owner_id)
    plan_root = _plan_root(db, task, owner_id=owner_id)
    plan_item: dict[str, Any] | None = None
    plan_binding_valid = True
    plan_data: dict[str, Any] = {}
    if plan_root is not None:
        try:
            plan_data = _read_bound_plan(
                plan_root,
                owner_id=owner_id,
                expected_fingerprint=plan_root.decomposition_fingerprint,
            )
        except PlanApprovalError:
            plan_binding_valid = False
    if plan_root is not None and plan_root.id == task.id:
        plan_source = _plan_failure_source(db, plan_root, owner_id=owner_id)
        if plan_source is not None:
            source_task, job = plan_source
            approval = db.scalar(select(AgentPlanApproval).where(
                AgentPlanApproval.owner_id == owner_id,
                AgentPlanApproval.root_task_id == plan_root.id,
            ))
            request = db.get(AgentDelegationRequest, approval.admission_request_id) if approval else None
            edge = db.scalar(select(AgentDelegation).where(
                AgentDelegation.owner_id == owner_id,
                AgentDelegation.request_id == request.id,
                AgentDelegation.child_task_id == source_task.id,
            )) if request else None
            if edge is not None:
                items = plan_data.get("tasks")
                if isinstance(items, list) and 0 <= edge.child_ordinal < len(items):
                    candidate = items[edge.child_ordinal]
                    if isinstance(candidate, dict):
                        plan_item = candidate
    elif plan_root is not None:
        edge = db.scalar(select(AgentDelegation).where(
            AgentDelegation.owner_id == owner_id,
            AgentDelegation.child_task_id == task.id,
        ))
        if edge is not None:
            items = plan_data.get("tasks")
            if isinstance(items, list) and 0 <= edge.child_ordinal < len(items):
                candidate = items[edge.child_ordinal]
                if isinstance(candidate, dict):
                    plan_item = candidate

    if job is None or job.state not in {"failed", "cancelled", "retry_wait"}:
        raise AgentRecoveryError("No terminal failure or already-scheduled safe retry is available for assessment.")
    if job.resource_key != source_task.id or job.owner_id != owner_id:
        raise AgentRecoveryError("Failure job ownership or task binding is inconsistent.")
    execution, checkpoint = _load_execution(db, source_task, job, owner_id=owner_id)
    capability_ceiling: frozenset[str] | None = None
    provider_preference: str | None = None
    plan_assignment_valid = True
    if plan_item is not None:
        assigned = plan_item.get("assigned_agent")
        if not isinstance(assigned, dict):
            plan_assignment_valid = False
        else:
            raw_capabilities = assigned.get("effective_capabilities")
            if (
                not isinstance(raw_capabilities, list)
                or not all(isinstance(item, str) for item in raw_capabilities)
            ):
                plan_assignment_valid = False
            else:
                capability_ceiling = frozenset(raw_capabilities)
                raw_preference = assigned.get("provider_preference")
                if isinstance(raw_preference, str):
                    provider_preference = raw_preference
    if plan_assignment_valid:
        registry_current, replacement_agents = _replacement_candidates(
            db,
            source_task,
            registry=registry,
            capability_ceiling=capability_ceiling,
            provider_preference=provider_preference,
        )
    else:
        registry_current, replacement_agents = False, []
    registry_current = registry_current and plan_binding_valid
    if plan_root is not None:
        registry_current = registry_current and _definition_is_current(plan_root, registry=registry)
    classification = _classify(
        job=job,
        execution=execution,
        checkpoint=checkpoint,
        registry_current=registry_current,
    )

    source_plan_fingerprint = ""
    can_replan = False
    if plan_root is not None:
        approval = db.scalar(select(AgentPlanApproval).where(
            AgentPlanApproval.owner_id == owner_id,
            AgentPlanApproval.root_task_id == plan_root.id,
        ))
        request = db.get(AgentDelegationRequest, approval.admission_request_id) if approval else None
        source_plan_fingerprint = plan_root.decomposition_fingerprint
        source_plan_valid = bool(
            plan_root.status in {"failed", "cancelled"}
            and plan_root.decomposition_status == "approved"
            and approval is not None
            and approval.status == "approved"
            and approval.plan_fingerprint == source_plan_fingerprint
            and approval.binding_sha256 == source_plan_fingerprint
            and request is not None
            and request.owner_id == owner_id
            and request.parent_task_id == plan_root.id
            and request.status == "admitted"
            and _definition_is_current(plan_root, registry=registry)
        )
        lineage_ids = _lineage_task_ids(db, plan_root, owner_id=owner_id)
        revision_count = int(db.scalar(select(func.count()).select_from(AgentPlanRevision).where(
            AgentPlanRevision.owner_id == owner_id,
            AgentPlanRevision.chain_root_task_id.in_(lineage_ids),
        )) or 0)
        previous_recovery_count_stmt = select(func.count()).select_from(AgentFailureRecovery).where(
            AgentFailureRecovery.owner_id == owner_id,
            AgentFailureRecovery.task_id.in_(lineage_ids),
        )
        if excluding_recovery_id is not None:
            previous_recovery_count_stmt = previous_recovery_count_stmt.where(
                AgentFailureRecovery.id != excluding_recovery_id
            )
        recovery_count = int(db.scalar(previous_recovery_count_stmt) or 0)
        can_replan = source_plan_valid and revision_count < MAX_RECOVERY_CYCLES and recovery_count < MAX_RECOVERY_CYCLES

    retry_available = bool(
        job.state == "retry_wait"
        and job.retry_safe
        and job.attempt_count < min(job.max_attempts, get_settings().job_max_attempts)
        and classification != "uncertain_external_side_effect"
    )
    if classification == "uncertain_external_side_effect":
        can_replan = False
    if classification in {"permission_policy_rejection", "cancellation", "expired_execution_or_claim"}:
        can_replan = False
    replacement_available = bool(
        can_replan and classification == "agent_provider_unavailability" and replacement_agents
    )
    corrective_available = bool(
        can_replan and classification in {
            "recoverable_application_failure", "dependency_failure", "agent_provider_unavailability",
        }
    )
    options = [
        _option(
            "retry",
            retry_available,
            "M2 already scheduled this retry and confirms retry_safe plus the persisted attempt budget; no new job will be created.",
        ),
        _option(
            "replacement_agent",
            replacement_available,
            "A revised plan may use an M3.1 candidate under the original ceilings; the assigned plan still requires separate approval and admission.",
        ),
        _option(
            "corrective_task",
            corrective_available,
            "M4.3 can propose corrective unsatisfied work from verified results; no child or job is created here.",
        ),
        _option(
            "replan",
            corrective_available,
            "M4.3 can produce a bounded revision; its existing approval and admission gates remain mandatory.",
        ),
        _option(
            "human_intervention",
            True,
            "No new work is admitted; inspect the original failure and decide separately.",
        ),
    ]
    if retry_available:
        recommended_action = "retry"
    elif replacement_available:
        recommended_action = "replacement_agent"
    elif corrective_available:
        recommended_action = "replan"
    else:
        recommended_action = "human_intervention"

    evidence: dict[str, Any] = {
        "source_task_id": source_task.id,
        "source_job_id": job.id,
        "job_state": job.state,
        "attempt_count": job.attempt_count,
        "attempt_limit": min(job.max_attempts, get_settings().job_max_attempts),
        "retry_safe": bool(job.retry_safe),
        "error_classification": classification,
        "execution_status": execution.status if execution is not None else "not_started",
        "execution_id": execution.id if execution is not None else None,
        "checkpoint_version": checkpoint.version if checkpoint is not None else None,
        "checkpoint_phase": checkpoint.phase if checkpoint is not None else None,
        "checkpoint_generation": checkpoint.ownership_generation if checkpoint is not None else None,
        "registry_current": registry_current,
        "agent_id": source_task.agent_id,
        "registry_version": source_task.registry_version,
        "definition_fingerprint": source_task.definition_fingerprint,
        "privacy_ceiling": source_task.privacy_ceiling,
        "source_plan_fingerprint": source_plan_fingerprint,
    }
    fingerprint_data = {
        "owner_id": owner_id,
        "task_id": task.id,
        "plan_root_task_id": plan_root.id if plan_root else None,
        "source_task_id": source_task.id,
        "source_job_id": job.id,
        "source_execution_id": execution.id if execution is not None else None,
        "checkpoint_version": checkpoint.version if checkpoint is not None else None,
        "checkpoint_phase": checkpoint.phase if checkpoint is not None else None,
        "checkpoint_steps_sha256": checkpoint.task_steps_sha256 if checkpoint is not None else None,
        "job_state": job.state,
        "attempt_count": job.attempt_count,
        "error_classification": job.error_classification,
        "task_status": source_task.status,
        "execution_generation": source_task.execution_generation,
        "source_agent_id": source_task.agent_id,
        "source_registry_version": source_task.registry_version,
        "source_definition_fingerprint": source_task.definition_fingerprint,
        "source_privacy_ceiling": source_task.privacy_ceiling,
        "plan_fingerprint": source_plan_fingerprint,
        "registry_current": registry_current,
        "replacement_agents": replacement_agents,
        "classification": classification,
        "recommended_action": recommended_action,
        "available_actions": options,
    }
    return _FailureSnapshot(
        task=task,
        plan_root=plan_root,
        source_task=source_task,
        job=job,
        execution=execution,
        checkpoint=checkpoint,
        classification=classification,
        fingerprint=_digest(_canonical_json(fingerprint_data)),
        evidence=evidence,
        options=options,
        replacement_agents=replacement_agents,
        recommended_action=recommended_action,
        source_plan_fingerprint=source_plan_fingerprint,
        source_registry_current=registry_current,
    )


def _authorize(db: Session, operation: str, *, owner_id: str, recovery: AgentFailureRecovery | None = None,
               task_id: str | None = None, fingerprint: str | None = None) -> None:
    payload: dict[str, Any] = {
        "owner_id": owner_id,
        "task_id": task_id or (recovery.task_id if recovery is not None else ""),
    }
    if recovery is not None:
        payload["recovery_id"] = recovery.id
        fingerprint = recovery.failure_fingerprint
    payload["failure_fingerprint"] = fingerprint or ""
    decision = SecurityAuthority(db).authorize(
        "agent_runtime",
        resource_summary=operation,
        payload=payload,
        allow_daily_policy=False,
    )
    if not decision.allowed:
        raise AgentRecoveryError("SecurityAuthority denied the recovery operation.")


def _serialize(recovery: AgentFailureRecovery, *, history: list[AgentFailureRecoveryEvent] | None = None) -> dict[str, Any]:
    try:
        evidence = json.loads(recovery.evidence_json)
        options = json.loads(recovery.options_json)
        replacements = json.loads(recovery.replacement_agents_json)
    except (TypeError, ValueError) as exc:
        raise AgentRecoveryError("Persisted recovery evidence is malformed.") from exc
    if not isinstance(evidence, dict) or not isinstance(options, list) or not isinstance(replacements, list):
        raise AgentRecoveryError("Persisted recovery evidence has an invalid shape.")
    result: dict[str, Any] = {
        "id": recovery.id,
        "owner_id": recovery.owner_id,
        "task_id": recovery.task_id,
        "plan_root_task_id": recovery.plan_root_task_id,
        "source_job_id": recovery.source_job_id,
        "source_execution_id": recovery.source_execution_id,
        "failure_fingerprint": recovery.failure_fingerprint,
        "classification": recovery.classification,
        "recommended_action": recovery.recommended_action,
        "evidence": evidence,
        "options": options,
        "replacement_agents": replacements,
        "source_agent_id": recovery.source_agent_id,
        "source_registry_version": recovery.source_registry_version,
        "source_definition_fingerprint": recovery.source_definition_fingerprint,
        "privacy_ceiling": recovery.privacy_ceiling,
        "source_plan_fingerprint": recovery.source_plan_fingerprint,
        "status": recovery.status,
        "approved_action": recovery.approved_action,
        "admitted_task_id": recovery.admitted_task_id,
        "expires_at": recovery.expires_at,
        "created_at": recovery.created_at,
        "decided_at": recovery.decided_at,
    }
    if history is not None:
        parsed_history: list[dict[str, Any]] = []
        for event in history:
            try:
                detail = json.loads(event.detail_json)
            except (TypeError, ValueError) as exc:
                raise AgentRecoveryError("Persisted recovery history is malformed.") from exc
            if not isinstance(detail, dict):
                raise AgentRecoveryError("Persisted recovery history has an invalid shape.")
            parsed_history.append({
                "id": event.id,
                "event_type": event.event_type,
                "detail": detail,
                "created_at": event.created_at,
            })
        result["history"] = parsed_history
    return result


def _history_for(db: Session, recovery: AgentFailureRecovery) -> list[AgentFailureRecoveryEvent]:
    return list(db.scalars(select(AgentFailureRecoveryEvent).where(
        AgentFailureRecoveryEvent.owner_id == recovery.owner_id,
        AgentFailureRecoveryEvent.recovery_id == recovery.id,
    ).order_by(AgentFailureRecoveryEvent.created_at, AgentFailureRecoveryEvent.id)).all())


def _expire_due_recovery(db: Session, recovery: AgentFailureRecovery) -> bool:
    if recovery.status not in {"proposed", "approved"} or recovery.expires_at > utcnow():
        return False
    recovery.status = "expired"
    recovery.decided_at = utcnow()
    _event(db, recovery, "expired", {"reason": "approval_ttl_elapsed"})
    return True


def assess_failure(
    db: Session,
    *,
    task_id: str,
    owner_id: str,
    registry: AgentRegistry | None = None,
) -> AgentFailureRecovery:
    active_registry = registry or get_agent_registry()
    _begin_immediate(db)
    try:
        snapshot = _failure_snapshot(
            db, task_id=task_id, owner_id=owner_id, registry=active_registry
        )
        _authorize(
            db, "agent_failure_recovery_assess", owner_id=owner_id,
            task_id=task_id, fingerprint=snapshot.fingerprint,
        )
        existing = db.scalar(select(AgentFailureRecovery).where(
            AgentFailureRecovery.owner_id == owner_id,
            AgentFailureRecovery.task_id == task_id,
            AgentFailureRecovery.failure_fingerprint == snapshot.fingerprint,
        ))
        if existing is not None:
            db.commit()
            return existing
        recovery = AgentFailureRecovery(
            id=str(uuid4()),
            owner_id=owner_id,
            task_id=task_id,
            plan_root_task_id=snapshot.plan_root.id if snapshot.plan_root else None,
            source_job_id=snapshot.job.id,
            source_execution_id=snapshot.execution.id if snapshot.execution else None,
            failure_fingerprint=snapshot.fingerprint,
            classification=snapshot.classification,
            recommended_action=snapshot.recommended_action,
            evidence_json=_canonical_json(snapshot.evidence),
            options_json=_canonical_json(snapshot.options),
            replacement_agents_json=_canonical_json(snapshot.replacement_agents),
            source_agent_id=snapshot.source_task.agent_id,
            source_registry_version=snapshot.source_task.registry_version,
            source_definition_fingerprint=snapshot.source_task.definition_fingerprint,
            privacy_ceiling=snapshot.source_task.privacy_ceiling,
            source_plan_fingerprint=snapshot.source_plan_fingerprint,
            status="proposed",
            expires_at=utcnow() + RECOVERY_TTL,
        )
        db.add(recovery)
        db.flush()
        _event(db, recovery, "assessed", {
            "classification": recovery.classification,
            "recommended_action": recovery.recommended_action,
            "failure_fingerprint": recovery.failure_fingerprint,
            "source_job_id": recovery.source_job_id,
        })
        db.commit()
        db.refresh(recovery)
        return recovery
    except Exception:
        if db.in_transaction():
            db.rollback()
        raise


def list_recoveries(
    db: Session,
    *,
    task_id: str,
    owner_id: str,
    limit: int = 10,
) -> list[dict[str, Any]]:
    if db.scalar(select(AgentTask.id).where(
        AgentTask.id == task_id, AgentTask.owner_id == owner_id,
    )) is None:
        raise LookupError("Agent task not found.")
    recoveries = db.scalars(select(AgentFailureRecovery).where(
        AgentFailureRecovery.owner_id == owner_id,
        AgentFailureRecovery.task_id == task_id,
    ).order_by(AgentFailureRecovery.created_at.desc(), AgentFailureRecovery.id.desc()).limit(max(1, min(limit, 20)))).all()
    expired = False
    for item in recoveries:
        expired = _expire_due_recovery(db, item) or expired
    if expired:
        db.commit()
    return [
        _serialize(item, history=_history_for(db, item))
        for item in recoveries
    ]


def decide_recovery(
    db: Session,
    *,
    recovery_id: str,
    owner_id: str,
    decision: RecoveryDecision,
    action: RecoveryAction,
    registry: AgentRegistry | None = None,
) -> dict[str, Any]:
    active_registry = registry or get_agent_registry()
    _begin_immediate(db)
    try:
        recovery = db.scalar(select(AgentFailureRecovery).where(
            AgentFailureRecovery.id == recovery_id,
            AgentFailureRecovery.owner_id == owner_id,
        ))
        if recovery is None:
            raise LookupError("Recovery assessment not found.")
        if recovery.status in {"approved", "rejected"}:
            if recovery.status == ("approved" if decision == "approve" else "rejected") and (
                recovery.approved_action == action
            ):
                db.commit()
                return _serialize(recovery, history=_history_for(db, recovery))
            raise AgentRecoveryError("Recovery assessment already has a different terminal decision.")
        if recovery.status != "proposed":
            raise AgentRecoveryError("Recovery assessment is no longer reviewable.")
        if recovery.expires_at <= utcnow():
            recovery.status = "expired"
            recovery.decided_at = utcnow()
            _event(db, recovery, "expired", {"reason": "approval_ttl_elapsed"})
            db.commit()
            raise AgentRecoveryError("Recovery assessment expired.")
        snapshot = _failure_snapshot(
            db,
            task_id=recovery.task_id,
            owner_id=owner_id,
            registry=active_registry,
            excluding_recovery_id=recovery.id,
        )
        if snapshot.fingerprint != recovery.failure_fingerprint:
            recovery.status = "blocked"
            recovery.decided_at = utcnow()
            _event(db, recovery, "blocked", {"reason": "failure_state_changed"})
            db.commit()
            raise AgentRecoveryError("Failure evidence changed; create a fresh recovery assessment.")
        options = json.loads(recovery.options_json)
        selected = next((
            item for item in options
            if isinstance(item, dict) and item.get("action") == action and item.get("available") is True
        ), None)
        if selected is None:
            raise AgentRecoveryError("The selected recovery action is unavailable under current limits.")
        if decision == "approve" and action not in _ACTIONS_REQUIRING_APPROVAL:
            raise AgentRecoveryError("Only a material recovery proposal can be approved for admission.")
        _authorize(db, "agent_failure_recovery_decide", owner_id=owner_id, recovery=recovery)
        recovery.status = "approved" if decision == "approve" else "rejected"
        recovery.approved_action = action
        recovery.decided_at = utcnow()
        _event(db, recovery, recovery.status, {
            "action": action,
            "failure_fingerprint": recovery.failure_fingerprint,
        })
        db.commit()
        db.refresh(recovery)
        return _serialize(recovery, history=_history_for(db, recovery))
    except Exception:
        if db.in_transaction():
            db.rollback()
        raise


async def admit_recovery(
    db: Session,
    router: IntelligenceRouter,
    *,
    recovery_id: str,
    owner_id: str,
    registry: AgentRegistry | None = None,
) -> dict[str, Any]:
    active_registry = registry or get_agent_registry()
    _begin_immediate(db)
    try:
        recovery = db.scalar(select(AgentFailureRecovery).where(
            AgentFailureRecovery.id == recovery_id,
            AgentFailureRecovery.owner_id == owner_id,
        ))
        if recovery is None:
            raise LookupError("Recovery assessment not found.")
        if recovery.status == "admitted":
            if recovery.admitted_task_id is not None:
                task = db.scalar(select(AgentTask).where(
                    AgentTask.id == recovery.admitted_task_id,
                    AgentTask.owner_id == owner_id,
                ))
                if task is None:
                    raise AgentRecoveryError("Admitted recovery proposal is unavailable.")
            db.commit()
            return _serialize(recovery, history=_history_for(db, recovery))
        if recovery.status != "approved" or recovery.approved_action not in _ACTIONS_REQUIRING_APPROVAL:
            raise AgentRecoveryError("Recovery requires explicit approval before admission.")
        if recovery.expires_at <= utcnow():
            recovery.status = "expired"
            recovery.decided_at = utcnow()
            _event(db, recovery, "expired", {"reason": "approval_ttl_elapsed"})
            db.commit()
            raise AgentRecoveryError("Recovery assessment expired.")
        snapshot = _failure_snapshot(
            db,
            task_id=recovery.task_id,
            owner_id=owner_id,
            registry=active_registry,
            excluding_recovery_id=recovery.id,
        )
        if (
            snapshot.fingerprint != recovery.failure_fingerprint
            or snapshot.source_plan_fingerprint != recovery.source_plan_fingerprint
            or not snapshot.source_registry_current
        ):
            recovery.status = "blocked"
            recovery.decided_at = utcnow()
            _event(db, recovery, "blocked", {"reason": "security_or_failure_binding_changed"})
            db.commit()
            raise AgentRecoveryError("Failure, registry, permission, or privacy binding changed; recovery was blocked.")
        option = next((
            item for item in json.loads(recovery.options_json)
            if isinstance(item, dict)
            and item.get("action") == recovery.approved_action
            and item.get("available") is True
        ), None)
        if option is None:
            raise AgentRecoveryError("The approved recovery action is no longer available.")
        _authorize(db, "agent_failure_recovery_admit", owner_id=owner_id, recovery=recovery)
        if recovery.approved_action == "retry":
            raise AgentRecoveryError("A retry is not admitted here; only the already-scheduled M2 retry may run.")
        root_task_id = recovery.plan_root_task_id
        if root_task_id is None or not recovery.source_plan_fingerprint:
            raise AgentRecoveryError("No admitted decomposition plan is available for controlled recovery.")
        db.commit()
    except Exception:
        if db.in_transaction():
            db.rollback()
        raise

    if recovery.approved_action == "replacement_agent":
        reason = (
            "Failure analysis found agent/provider unavailability. Propose unsatisfied work through current "
            "M3.1 routing, without widening the original permissions or privacy ceiling."
        )
    elif recovery.approved_action == "corrective_task":
        reason = (
            "Failure analysis found an application or dependency failure. Propose only corrective unsatisfied "
            "work from verified results, preserving completed work and the original scope."
        )
    else:
        reason = (
            f"Controlled recovery for failure classification {recovery.classification}; propose only "
            "verified unsatisfied work within the existing task, permission, and privacy bounds."
        )
    try:
        revision_task = await propose_decomposition_revision(
            db,
            router,
            task_id=root_task_id,
            owner_id=owner_id,
            plan_fingerprint=recovery.source_plan_fingerprint,
            request_key=f"recovery-{recovery.id}",
            reason=reason,
            registry=active_registry,
        )
    except (PlanReplanningError, PlanExecutionError) as exc:
        raise AgentRecoveryError("Existing M4.3 validation rejected this recovery proposal.") from exc

    db.expire_all()
    _begin_immediate(db)
    try:
        current = db.scalar(select(AgentFailureRecovery).where(
            AgentFailureRecovery.id == recovery_id,
            AgentFailureRecovery.owner_id == owner_id,
        ))
        if current is None:
            raise AgentRecoveryError("Recovery assessment disappeared before its proposal was recorded.")
        if (
            current.status == "admitted"
            and current.admitted_task_id == revision_task.id
            and current.approved_action == recovery.approved_action
        ):
            db.commit()
            return _serialize(current, history=_history_for(db, current))
        if current.status != "approved" or current.approved_action != recovery.approved_action:
            raise AgentRecoveryError("Recovery approval changed before its proposal was recorded.")
        _authorize(db, "agent_failure_recovery_admit", owner_id=owner_id, recovery=current)
        current.status = "admitted"
        current.admitted_task_id = revision_task.id
        current.decided_at = utcnow()
        _event(db, current, "admitted", {
            "action": current.approved_action,
            "admitted_task_id": revision_task.id,
            "revision_fingerprint": revision_task.decomposition_fingerprint,
        })
        db.commit()
        db.refresh(current)
        return _serialize(current, history=_history_for(db, current))
    except Exception:
        if db.in_transaction():
            db.rollback()
        raise


def recovery_history(
    db: Session,
    *,
    recovery_id: str,
    owner_id: str,
) -> dict[str, Any]:
    recovery = db.scalar(select(AgentFailureRecovery).where(
        AgentFailureRecovery.id == recovery_id,
        AgentFailureRecovery.owner_id == owner_id,
    ))
    if recovery is None:
        raise LookupError("Recovery assessment not found.")
    if _expire_due_recovery(db, recovery):
        db.commit()
    return _serialize(recovery, history=_history_for(db, recovery))
