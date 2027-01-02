from __future__ import annotations

from fastapi import APIRouter, Depends, Header, HTTPException, Query, Request
from sqlalchemy import select
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session

from app.agents.orchestrator import AgentOrchestrator
from app.agents.decomposition import TaskDecompositionError
from app.agents.plan_approval import PlanApprovalError, decide_decomposition_plan
from app.agents.plan_execution import PlanExecutionError, decomposition_execution_status
from app.agents.recovery import (
    AgentRecoveryError,
    admit_recovery,
    assess_failure,
    decide_recovery,
    list_recoveries,
    recovery_history,
)
from app.agents.replanning import PlanReplanningError, propose_decomposition_revision
from app.agents.registry import definition_fingerprint, get_agent_registry
from app.core.database import get_db
from app.intelligence.router import get_router
from app.jobs.service import JobConflictError, JobService, safe_job_summary
from app.core.config import get_settings
from app.schemas.schemas import (
    AgentDefinitionOut,
    AgentExecutionOut,
    AgentPlanRequest,
    AgentTaskOut,
    AgentTaskExecutionJobRequest,
    AgentMemoryContextOut,
    AgentFailureRecoveryDecisionRequest,
    AgentFailureRecoveryOut,
    DecompositionPlanApprovalOut,
    DecompositionPlanEventOut,
    DecompositionPlanExecutionOut,
    DecompositionPlanDecisionRequest,
    DecompositionPlanReplanRequest,
    BackgroundJobOut,
    JobWorkerHealthOut,
    ToolExecuteRequest,
    ToolExecutionOut,
    ToolSpec,
)
from app.security.auth import require_owner_auth
from app.security.auth import stable_owner_id
from app.models.entities import AgentPlanEvent
from app.models.entities import AgentDelegation, AgentExecution
from app.memory.service import MemoryService
from app.security.zones import sanitize_sensitive_text
from app.tools.registry import ToolRegistry

router = APIRouter()


def _job_owner_id(_actor: str) -> str:
    return stable_owner_id(_actor)


@router.get("/tools", response_model=list[ToolSpec])
def list_tools(
    db: Session = Depends(get_db),
    _actor: str = Depends(require_owner_auth),
) -> list[ToolSpec]:
    return ToolRegistry(db).list_tools()


@router.post("/tools/execute", response_model=ToolExecutionOut)
def execute_tool(
    payload: ToolExecuteRequest,
    db: Session = Depends(get_db),
    _actor: str = Depends(require_owner_auth),
) -> ToolExecutionOut:
    result = ToolRegistry(db).execute(
        payload.tool_name,
        payload.arguments,
        approved=payload.approved,
        approval_id=payload.approval_id,
    )
    return ToolExecutionOut.model_validate(result)


@router.get("/tools/history", response_model=list[ToolExecutionOut])
def tool_history(
    db: Session = Depends(get_db),
    _actor: str = Depends(require_owner_auth),
) -> list[ToolExecutionOut]:
    return [ToolExecutionOut.model_validate(row) for row in ToolRegistry(db).list_history()]


@router.post("/agent/plan", response_model=AgentTaskOut, status_code=201)
async def create_agent_plan(
    payload: AgentPlanRequest,
    db: Session = Depends(get_db),
    actor: str = Depends(require_owner_auth),
) -> AgentTaskOut:
    try:
        task = await AgentOrchestrator(db, get_router()).plan(
            payload.objective,
            owner_id=stable_owner_id(actor),
            agent_id=payload.agent_id,
            privacy_ceiling=payload.privacy_ceiling,
            task_type=payload.task_type,
            required_capabilities=tuple(payload.required_capabilities),
        )
    except (LookupError, PermissionError) as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except TaskDecompositionError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    return AgentTaskOut.model_validate(task)


@router.get("/agent/registry", response_model=list[AgentDefinitionOut])
def list_agents(_actor: str = Depends(require_owner_auth)) -> list[AgentDefinitionOut]:
    return [AgentDefinitionOut(
        agent_id=item.agent_id,
        display_name=item.display_name,
        description=item.description,
        role=item.role,
        capabilities=sorted(item.capabilities),
        allowed_tool_categories=sorted(item.allowed_tool_categories),
        provider_preference=item.provider_preference,
        preferred_model=item.preferred_model,
        enabled=item.enabled,
        version=item.version,
        definition_fingerprint=definition_fingerprint(item),
        context_access=item.context_access,
        memory_access=item.memory_access,
        task_specializations=sorted(item.task_specializations),
    ) for item in get_agent_registry().list_enabled()]


@router.get("/agent/tasks", response_model=list[AgentTaskOut])
def list_agent_tasks(
    db: Session = Depends(get_db),
    actor: str = Depends(require_owner_auth),
) -> list[AgentTaskOut]:
    owner_id = stable_owner_id(actor)
    return [AgentTaskOut.model_validate(t) for t in AgentOrchestrator(db, get_router()).list_tasks(owner_id=owner_id)]


@router.get(
    "/agent/tasks/{task_id}/memory-context",
    response_model=list[AgentMemoryContextOut],
)
def get_agent_task_memory_context(
    task_id: str,
    db: Session = Depends(get_db),
    actor: str = Depends(require_owner_auth),
) -> list[AgentMemoryContextOut]:
    owner_id = stable_owner_id(actor)
    task = AgentOrchestrator(db, get_router()).get_task(task_id, owner_id=owner_id)
    if task is None:
        raise HTTPException(status_code=404, detail="Agent task not found")
    registry = get_agent_registry()
    try:
        definition = registry.resolve(task.agent_id, task.registry_version)
    except (LookupError, PermissionError) as exc:
        raise HTTPException(status_code=409, detail="Agent memory context is unavailable for this registry version.") from exc
    if definition_fingerprint(definition) != task.definition_fingerprint:
        raise HTTPException(status_code=409, detail="Agent definition changed; memory context is unavailable.")
    memory_access = definition.memory_access
    edge = db.scalar(select(AgentDelegation).where(
        AgentDelegation.owner_id == owner_id,
        AgentDelegation.child_task_id == task.id,
    ))
    if edge is not None:
        parent = db.get(AgentExecution, edge.parent_execution_id)
        if parent is None or parent.owner_id != owner_id:
            raise HTTPException(status_code=409, detail="Delegated memory authorization is unavailable.")
        try:
            parent_definition = registry.resolve(parent.agent_id, parent.registry_version)
        except (LookupError, PermissionError) as exc:
            raise HTTPException(status_code=409, detail="Delegated memory authorization is unavailable.") from exc
        if definition_fingerprint(parent_definition) != parent.definition_fingerprint:
            raise HTTPException(status_code=409, detail="Delegated memory authorization changed.")
        if parent_definition.memory_access != "owner_memory":
            memory_access = "none"
    try:
        context = MemoryService(db, owner_id=owner_id).context_for_display(
            task.memory_context_json,
            agent_id=task.agent_id,
            privacy_ceiling=task.privacy_ceiling,
            memory_access=memory_access,
            registry=registry,
        )
    except PermissionError as exc:
        raise HTTPException(status_code=409, detail="Persisted agent memory context is invalid.") from exc
    return [AgentMemoryContextOut.model_validate(item) for item in context]


@router.post("/agent/tasks/{task_id}/approve", response_model=AgentTaskOut)
def approve_agent_task(
    task_id: str,
    db: Session = Depends(get_db),
    actor: str = Depends(require_owner_auth),
) -> AgentTaskOut:
    task = AgentOrchestrator(db, get_router()).get_task(task_id, owner_id=stable_owner_id(actor))
    if not task:
        raise HTTPException(status_code=404, detail="Agent task not found")
    if task.requires_approval:
        raise HTTPException(
            status_code=409,
            detail="Agent steps cannot be approved directly. Create and approve exact server-side ApprovalRequests, then execute with their approval_id values.",
        )
    return AgentTaskOut.model_validate(task)


@router.post(
    "/agent/tasks/{task_id}/decomposition/decision",
    response_model=DecompositionPlanApprovalOut,
)
def decide_agent_decomposition_plan(
    task_id: str,
    payload: DecompositionPlanDecisionRequest,
    db: Session = Depends(get_db),
    actor: str = Depends(require_owner_auth),
) -> DecompositionPlanApprovalOut:
    try:
        approval = decide_decomposition_plan(
            db,
            task_id=task_id,
            owner_id=stable_owner_id(actor),
            plan_fingerprint=payload.plan_fingerprint,
            decision=payload.decision,
            registry=get_agent_registry(),
        )
    except PlanApprovalError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    return DecompositionPlanApprovalOut.model_validate(approval)


@router.post(
    "/agent/tasks/{task_id}/decomposition/replan",
    response_model=AgentTaskOut,
)
async def propose_agent_decomposition_revision(
    task_id: str,
    payload: DecompositionPlanReplanRequest,
    db: Session = Depends(get_db),
    actor: str = Depends(require_owner_auth),
) -> AgentTaskOut:
    owner_id = stable_owner_id(actor)
    if AgentOrchestrator(db, get_router()).get_task(task_id, owner_id=owner_id) is None:
        raise HTTPException(status_code=404, detail="Agent task not found")
    try:
        task = await propose_decomposition_revision(
            db,
            get_router(),
            task_id=task_id,
            owner_id=owner_id,
            plan_fingerprint=payload.plan_fingerprint,
            request_key=payload.request_key,
            reason=payload.reason,
            registry=get_agent_registry(),
        )
    except PlanReplanningError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except TaskDecompositionError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except OperationalError as exc:
        raise HTTPException(
            status_code=503,
            detail="Plan revision is temporarily unavailable; retry with the same request key.",
        ) from exc
    return AgentTaskOut.model_validate(task)


@router.post(
    "/agent/tasks/{task_id}/recoveries/assess",
    response_model=AgentFailureRecoveryOut,
)
def assess_agent_task_failure(
    task_id: str,
    db: Session = Depends(get_db),
    actor: str = Depends(require_owner_auth),
) -> AgentFailureRecoveryOut:
    try:
        assessment = assess_failure(
            db,
            task_id=task_id,
            owner_id=stable_owner_id(actor),
            registry=get_agent_registry(),
        )
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except AgentRecoveryError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    return AgentFailureRecoveryOut.model_validate(recovery_history(
        db,
        recovery_id=assessment.id,
        owner_id=stable_owner_id(actor),
    ))


@router.get(
    "/agent/tasks/{task_id}/recoveries",
    response_model=list[AgentFailureRecoveryOut],
)
def list_agent_task_recoveries(
    task_id: str,
    limit: int = Query(default=10, ge=1, le=20),
    db: Session = Depends(get_db),
    actor: str = Depends(require_owner_auth),
) -> list[AgentFailureRecoveryOut]:
    try:
        records = list_recoveries(
            db,
            task_id=task_id,
            owner_id=stable_owner_id(actor),
            limit=limit,
        )
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    return [AgentFailureRecoveryOut.model_validate(item) for item in records]


@router.post(
    "/agent/recoveries/{recovery_id}/decision",
    response_model=AgentFailureRecoveryOut,
)
def decide_agent_failure_recovery(
    recovery_id: str,
    payload: AgentFailureRecoveryDecisionRequest,
    db: Session = Depends(get_db),
    actor: str = Depends(require_owner_auth),
) -> AgentFailureRecoveryOut:
    try:
        result = decide_recovery(
            db,
            recovery_id=recovery_id,
            owner_id=stable_owner_id(actor),
            decision=payload.decision,
            action=payload.action,
            registry=get_agent_registry(),
        )
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except AgentRecoveryError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    return AgentFailureRecoveryOut.model_validate(result)


@router.post(
    "/agent/recoveries/{recovery_id}/admit",
    response_model=AgentFailureRecoveryOut,
)
async def admit_agent_failure_recovery(
    recovery_id: str,
    db: Session = Depends(get_db),
    actor: str = Depends(require_owner_auth),
) -> AgentFailureRecoveryOut:
    try:
        result = await admit_recovery(
            db,
            get_router(),
            recovery_id=recovery_id,
            owner_id=stable_owner_id(actor),
            registry=get_agent_registry(),
        )
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except AgentRecoveryError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except OperationalError as exc:
        raise HTTPException(
            status_code=503,
            detail="Recovery admission is temporarily unavailable; retry the same request.",
        ) from exc
    return AgentFailureRecoveryOut.model_validate(result)


@router.get(
    "/agent/tasks/{task_id}/decomposition/events",
    response_model=list[DecompositionPlanEventOut],
)
def list_agent_decomposition_events(
    task_id: str,
    db: Session = Depends(get_db),
    actor: str = Depends(require_owner_auth),
) -> list[DecompositionPlanEventOut]:
    owner_id = stable_owner_id(actor)
    task = AgentOrchestrator(db, get_router()).get_task(task_id, owner_id=owner_id)
    if task is None:
        raise HTTPException(status_code=404, detail="Agent task not found")
    events = db.scalars(
        select(AgentPlanEvent)
        .where(
            AgentPlanEvent.root_task_id == task_id,
            AgentPlanEvent.owner_id == owner_id,
        )
        .order_by(AgentPlanEvent.created_at, AgentPlanEvent.id)
    ).all()
    result: list[DecompositionPlanEventOut] = []
    for event in events:
        detail_json = event.detail_json
        if sanitize_sensitive_text(detail_json) != detail_json:
            detail_json = '{"redacted":true}'
        result.append(DecompositionPlanEventOut(
            id=event.id,
            owner_id=event.owner_id,
            root_task_id=event.root_task_id,
            plan_fingerprint=event.plan_fingerprint,
            event_type=event.event_type,
            detail_json=detail_json,
            created_at=event.created_at,
        ))
    return result


@router.get(
    "/agent/tasks/{task_id}/decomposition/status",
    response_model=DecompositionPlanExecutionOut,
)
def get_agent_decomposition_execution_status(
    task_id: str,
    db: Session = Depends(get_db),
    actor: str = Depends(require_owner_auth),
) -> DecompositionPlanExecutionOut:
    owner_id = stable_owner_id(actor)
    if AgentOrchestrator(db, get_router()).get_task(task_id, owner_id=owner_id) is None:
        raise HTTPException(status_code=404, detail="Agent task not found")
    try:
        status = decomposition_execution_status(db, task_id=task_id, owner_id=owner_id)
    except PlanExecutionError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    return DecompositionPlanExecutionOut.model_validate(status)


@router.post("/agent/tasks/{task_id}/execute", response_model=AgentTaskOut)
def execute_agent_task(
    task_id: str,
    approved: bool = False,
    approval_id: str | None = None,
    approval_ids: list[str] = Query(default=[]),
    db: Session = Depends(get_db),
    actor: str = Depends(require_owner_auth),
) -> AgentTaskOut:
    try:
        task = AgentOrchestrator(db, get_router()).execute(
            task_id,
            approved=approved,
            approval_id=approval_id,
            approval_ids=approval_ids,
            owner_id=stable_owner_id(actor),
        )
    except (LookupError, PermissionError) as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    if not task:
        raise HTTPException(status_code=404, detail="Agent task not found")
    return AgentTaskOut.model_validate(task)


@router.get("/agent/tasks/{task_id}/executions", response_model=list[AgentExecutionOut])
def list_agent_executions(
    task_id: str,
    db: Session = Depends(get_db),
    actor: str = Depends(require_owner_auth),
) -> list[AgentExecutionOut]:
    executions = AgentOrchestrator(db, get_router()).list_executions(
        task_id, owner_id=stable_owner_id(actor)
    )
    if not executions:
        raise HTTPException(status_code=404, detail="Agent task not found")
    return [AgentExecutionOut.model_validate(item) for item in executions]


@router.post("/jobs", response_model=BackgroundJobOut, status_code=202)
def create_job(
    payload: AgentTaskExecutionJobRequest,
    idempotency_key: str = Header(alias="Idempotency-Key"),
    db: Session = Depends(get_db),
    actor: str = Depends(require_owner_auth),
) -> BackgroundJobOut:
    settings = get_settings()
    try:
        job = JobService(
            db,
            max_attempts=settings.job_max_attempts,
            max_pending=settings.job_max_pending,
        ).create_agent_execution(
            owner_id=_job_owner_id(actor),
            task_id=payload.task_id,
            approval_ids=payload.approval_ids,
            idempotency_key=idempotency_key,
        )
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except OperationalError as exc:
        raise HTTPException(status_code=503, detail="Job queue is temporarily busy; retry with the same idempotency key.") from exc
    return BackgroundJobOut.model_validate(safe_job_summary(job))


@router.get("/jobs", response_model=list[BackgroundJobOut])
def list_jobs(
    limit: int = Query(default=50, ge=1, le=100),
    db: Session = Depends(get_db),
    actor: str = Depends(require_owner_auth),
) -> list[BackgroundJobOut]:
    jobs = JobService(db).list(_job_owner_id(actor), limit)
    return [BackgroundJobOut.model_validate(safe_job_summary(job)) for job in jobs]


@router.get("/jobs/worker/status", response_model=JobWorkerHealthOut)
def get_job_worker_status(
    request: Request,
    _actor: str = Depends(require_owner_auth),
) -> JobWorkerHealthOut:
    worker = getattr(request.app.state, "job_worker", None)
    if worker is None:
        return JobWorkerHealthOut(
            state="disabled",
            consecutive_errors=0,
            last_error="",
            last_success_at=None,
            last_poll_at=None,
        )
    return JobWorkerHealthOut.model_validate(worker.health_snapshot())


@router.get("/jobs/{job_id}", response_model=BackgroundJobOut)
def get_job(
    job_id: str,
    db: Session = Depends(get_db),
    actor: str = Depends(require_owner_auth),
) -> BackgroundJobOut:
    job = JobService(db).get(job_id, _job_owner_id(actor))
    if job is None:
        raise HTTPException(status_code=404, detail="Background job not found.")
    return BackgroundJobOut.model_validate(safe_job_summary(job))


@router.post("/jobs/{job_id}/cancel", response_model=BackgroundJobOut)
def cancel_job(
    job_id: str,
    db: Session = Depends(get_db),
    actor: str = Depends(require_owner_auth),
) -> BackgroundJobOut:
    try:
        job = JobService(db).cancel(job_id, _job_owner_id(actor))
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except JobConflictError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except OperationalError as exc:
        raise HTTPException(status_code=503, detail="Job cancellation is temporarily unavailable.") from exc
    return BackgroundJobOut.model_validate(safe_job_summary(job))
