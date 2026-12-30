from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy.orm import Session

from app.agents.orchestrator import AgentOrchestrator
from app.core.database import get_db
from app.intelligence.router import get_router
from app.schemas.schemas import (
    AgentPlanRequest,
    AgentTaskOut,
    ToolExecuteRequest,
    ToolExecutionOut,
    ToolSpec,
)
from app.security.auth import require_owner_auth
from app.tools.registry import ToolRegistry

router = APIRouter()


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
async def create_agent_plan(payload: AgentPlanRequest, db: Session = Depends(get_db)) -> AgentTaskOut:
    task = await AgentOrchestrator(db, get_router()).plan(payload.objective)
    return AgentTaskOut.model_validate(task)


@router.get("/agent/tasks", response_model=list[AgentTaskOut])
def list_agent_tasks(db: Session = Depends(get_db)) -> list[AgentTaskOut]:
    return [AgentTaskOut.model_validate(t) for t in AgentOrchestrator(db, get_router()).list_tasks()]


@router.post("/agent/tasks/{task_id}/approve", response_model=AgentTaskOut)
def approve_agent_task(
    task_id: str,
    db: Session = Depends(get_db),
    _actor: str = Depends(require_owner_auth),
) -> AgentTaskOut:
    task = AgentOrchestrator(db, get_router()).get_task(task_id)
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
    _actor: str = Depends(require_owner_auth),
) -> AgentTaskOut:
    task = AgentOrchestrator(db, get_router()).execute(
        task_id,
        approved=approved,
        approval_id=approval_id,
        approval_ids=approval_ids,
    )
    if not task:
        raise HTTPException(status_code=404, detail="Agent task not found")
    return AgentTaskOut.model_validate(task)
