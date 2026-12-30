from __future__ import annotations

from fastapi import APIRouter, Depends, Header, HTTPException, Query, Request
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session

from app.agents.orchestrator import AgentOrchestrator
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
    BackgroundJobOut,
    JobWorkerHealthOut,
    ToolExecuteRequest,
    ToolExecutionOut,
    ToolSpec,
)
from app.security.auth import require_owner_auth
from app.security.auth import stable_owner_id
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
        )
    except (LookupError, PermissionError) as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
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
    ) for item in get_agent_registry().list_enabled()]


@router.get("/agent/tasks", response_model=list[AgentTaskOut])
def list_agent_tasks(
    db: Session = Depends(get_db),
    actor: str = Depends(require_owner_auth),
) -> list[AgentTaskOut]:
    owner_id = stable_owner_id(actor)
    return [AgentTaskOut.model_validate(t) for t in AgentOrchestrator(db, get_router()).list_tasks(owner_id=owner_id)]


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
