from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models.entities import AgentDelegation, AgentExecution, AgentTask


def is_delegated_child_task(db: Session, task: AgentTask, *, owner_id: str) -> bool:
    """Identify an admitted child using its canonical edge or persisted run identity."""
    if task.owner_id != owner_id:
        return False
    edge_id = db.scalar(
        select(AgentDelegation.id).where(
            AgentDelegation.owner_id == owner_id,
            AgentDelegation.child_task_id == task.id,
        )
    )
    if edge_id is not None:
        return True
    if not task.last_execution_id:
        return False
    execution = db.scalar(
        select(AgentExecution).where(
            AgentExecution.id == task.last_execution_id,
            AgentExecution.owner_id == owner_id,
            AgentExecution.task_id == task.id,
        )
    )
    return execution is not None and (
        execution.parent_execution_id is not None or execution.status == "admitted"
    )
