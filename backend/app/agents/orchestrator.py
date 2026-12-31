from __future__ import annotations

import json
import re
from collections.abc import Callable
from datetime import datetime, timezone
from typing import Any
from uuid import uuid4

from sqlalchemy import desc, select
from sqlalchemy.orm import Session

from app.intelligence.router import IntelligenceRouter
from app.agents.checkpoints import (
    ExecutionCursor,
    append_background_checkpoint,
    fail_background_execution,
    has_safe_resume_checkpoint,
    start_or_resume_background_execution,
)
from app.agents.task_reservation import release_agent_task, reserve_agent_task
from app.agents.guards import is_delegated_child_task
from app.agents.registry import (
    KNOWN_CAPABILITIES,
    AgentDefinition,
    AgentExecutionContext,
    AgentRegistry,
    PrivacyCeiling,
    get_agent_registry,
    intersect_agent_permissions,
    pin_definition_version,
)
from app.models.entities import AgentExecution, AgentTask
from app.security.authority import SecurityAuthority
from app.tools.execution_fence import ExecutionCancelled
from app.tools.registry import ToolRegistry


def _extract_json_array(text: str) -> list[dict[str, Any]] | None:
    match = re.search(r"\[[\s\S]*\]", text)
    if not match:
        return None
    try:
        parsed = json.loads(match.group(0))
        if isinstance(parsed, list):
            return [item for item in parsed if isinstance(item, dict)]
    except Exception:
        return None
    return None


def _heuristic_plan(objective: str) -> list[dict[str, Any]]:
    obj = objective.lower()
    steps: list[dict[str, Any]] = []

    if any(k in obj for k in ["open ", "launch ", "vscode", "notepad", "calculator", "explorer", "terminal"]):
        app_guess = "vscode"
        for key in ["notepad", "calculator", "explorer", "terminal", "paint", "task_manager"]:
            if key in obj:
                app_guess = key
                break
        steps.append(
            {
                "id": 1,
                "title": f"Launch {app_guess}",
                "tool": "launch_app",
                "arguments": {"app_name": app_guess},
                "requires_approval": True,
                "status": "pending",
            }
        )

    if any(k in obj for k in ["system", "cpu", "ram", "health", "status", "performance", "hardware"]):
        steps.append(
            {
                "id": len(steps) + 1,
                "title": "Check live system telemetry",
                "tool": "system_status",
                "arguments": {},
                "requires_approval": False,
                "status": "pending",
            }
        )

    if any(k in obj for k in ["project", "analyze", "analyse", "codebase", "bug", "repo"]):
        steps.append(
            {
                "id": len(steps) + 1,
                "title": "Analyze approved workspace project",
                "tool": "analyze_project",
                "arguments": {},
                "requires_approval": False,
                "status": "pending",
            }
        )

    if any(k in obj for k in ["find", "search", "file"]):
        steps.append(
            {
                "id": len(steps) + 1,
                "title": "Search approved workspace files",
                "tool": "search_files",
                "arguments": {"query": "readme"},
                "requires_approval": False,
                "status": "pending",
            }
        )

    if not steps:
        steps = [
            {
                "id": 1,
                "title": "Gather current local system context",
                "tool": "system_status",
                "arguments": {},
                "requires_approval": False,
                "status": "pending",
            },
            {
                "id": 2,
                "title": "Check local timestamp for scheduling",
                "tool": "get_time",
                "arguments": {},
                "requires_approval": False,
                "status": "pending",
            },
            {
                "id": 3,
                "title": f"Review objective and prepare next action: {objective[:80]}",
                "tool": None,
                "arguments": {},
                "requires_approval": False,
                "status": "pending",
            },
        ]

    return steps


class AgentOrchestrator:
    def __init__(
        self,
        db: Session,
        router: IntelligenceRouter,
        registry: AgentRegistry | None = None,
    ) -> None:
        self.db = db
        self.router = router
        self.registry = registry or get_agent_registry()
        self.tools = ToolRegistry(db)
        self.security = SecurityAuthority(db)

    def list_tasks(self, limit: int = 50, *, owner_id: str = "owner") -> list[AgentTask]:
        return list(
            self.db.scalars(
                select(AgentTask).where(AgentTask.owner_id == owner_id)
                .order_by(desc(AgentTask.created_at)).limit(limit)
            ).all()
        )

    def get_task(self, task_id: str, *, owner_id: str = "owner") -> AgentTask | None:
        return self.db.scalar(select(AgentTask).where(
            AgentTask.id == task_id, AgentTask.owner_id == owner_id
        ))

    def list_executions(self, task_id: str, *, owner_id: str = "owner") -> list[AgentExecution]:
        if self.get_task(task_id, owner_id=owner_id) is None:
            return []
        return list(self.db.scalars(
            select(AgentExecution)
            .where(AgentExecution.task_id == task_id, AgentExecution.owner_id == owner_id)
            .order_by(desc(AgentExecution.created_at))
            .limit(50)
        ).all())

    async def plan(
        self,
        objective: str,
        *,
        owner_id: str = "owner",
        agent_id: str = "orbit.generalist",
        privacy_ceiling: PrivacyCeiling = "local_only",
    ) -> AgentTask:
        definition = self.registry.resolve(agent_id)
        fingerprint = pin_definition_version(self.db, definition)
        effective = intersect_agent_permissions(
            KNOWN_CAPABILITIES,
            "auto",
            definition,
            parent_privacy_ceiling=privacy_ceiling,
        )
        if "task.plan" not in effective.capabilities:
            raise PermissionError("Agent capability policy does not permit task planning.")
        decision = self.security.authorize(
            "agent_runtime",
            resource_summary="agent_plan",
            payload={"objective": objective.strip()},
            allow_daily_policy=False,
        )
        if not decision.allowed:
            safe_objective = "[redacted: sensitive objective blocked]" if decision.zone == "red" else objective.strip()
            task = AgentTask(
                owner_id=owner_id,
                agent_id=definition.agent_id,
                registry_version=definition.version,
                definition_fingerprint=fingerprint,
                privacy_ceiling=effective.privacy_ceiling,
                objective=safe_objective,
                status="cancelled",
                steps_json="[]",
                result_summary=decision.reason,
                requires_approval=False,
            )
            self.db.add(task)
            self.db.commit()
            self.db.refresh(task)
            return task

        allowed_tool_names = [
            t.name for t in self.tools.list_tools()
            if t.category in effective.allowed_tool_categories
        ]
        messages = [
            {
                "role": "system",
                "content": (
                    "You are ORBIT's task planner. Return ONLY a JSON array of 2-4 steps. "
                    f"Each step must have keys: id (int), title (str), tool (one of {allowed_tool_names} or null), "
                    "arguments (object), requires_approval (bool). Mark launch_app as requires_approval: true."
                ),
            },
            {"role": "user", "content": f"Objective: {objective}"},
        ]

        routed = await self.router.generate_with_offline_fallback(
            messages,
            fallback_text="",
            preference=effective.provider_preference,
            model=definition.preferred_model,
            privacy_ceiling=effective.privacy_ceiling,
        )
        steps = _extract_json_array(routed.result.text) if routed.result.text else None
        if not steps:
            steps = _heuristic_plan(objective)

        # Approval requirements come from SecurityAuthority, never model output.
        sanitized: list[dict[str, Any]] = []
        requires_approval = False
        for idx, step in enumerate(steps[:6], start=1):
            tool = step.get("tool")
            if tool not in allowed_tool_names:
                tool = None
            req_app = tool is not None and self.security.requires_approval(str(tool))
            if req_app:
                requires_approval = True
            sanitized.append(
                {
                    "id": idx,
                    "title": str(step.get("title", f"Step {idx}")),
                    "tool": tool,
                    "arguments": step.get("arguments") if isinstance(step.get("arguments"), dict) else {},
                    "requires_approval": req_app,
                    "status": "pending",
                    "output": None,
                }
            )

        task = AgentTask(
            owner_id=owner_id,
            agent_id=definition.agent_id,
            registry_version=definition.version,
            definition_fingerprint=fingerprint,
            privacy_ceiling=effective.privacy_ceiling,
            objective=objective.strip(),
            status="awaiting_approval" if requires_approval else "planned",
            steps_json=json.dumps(sanitized),
            requires_approval=requires_approval,
        )
        self.db.add(task)
        self.db.commit()
        self.db.refresh(task)
        return task

    def execute(
        self,
        task_id: str,
        approved: bool = False,
        approval_id: str | None = None,
        approval_ids: list[str] | None = None,
        owner_id: str = "owner",
        execution_fence: Callable[[], None] | None = None,
    ) -> AgentTask | None:
        _ = approved  # Caller-supplied boolean is never trusted for sensitive execution.
        task = self.get_task(task_id, owner_id=owner_id)
        if not task:
            return None
        if is_delegated_child_task(self.db, task, owner_id=owner_id):
            raise PermissionError("Admitted delegated child tasks cannot use ordinary AgentTask execution.")

        if task.status in {"cancelled", "completed", "failed"}:
            return task

        definition = self.registry.resolve(task.agent_id, task.registry_version)
        fingerprint = pin_definition_version(self.db, definition)
        if not task.definition_fingerprint or task.definition_fingerprint != fingerprint:
            raise PermissionError(
                "Agent task definition identity is missing or changed; re-plan under an explicit registry version."
            )
        if task.privacy_ceiling not in {"local_only", "cloud_allowed"}:
            raise PermissionError("Agent task privacy ceiling is missing or invalid.")
        effective = intersect_agent_permissions(
            KNOWN_CAPABILITIES,
            "auto",
            definition,
            parent_privacy_ceiling=task.privacy_ceiling,
        )

        decision = self.security.authorize(
            "agent_runtime",
            resource_summary=f"agent_task:{task.id}",
            payload={"task_id": task.id},
            allow_daily_policy=False,
        )
        if not decision.allowed:
            task.status = "cancelled"
            task.requires_approval = False
            task.result_summary = decision.reason
            self.db.commit()
            self.db.refresh(task)
            return task

        steps = json.loads(task.steps_json or "[]")
        sensitive_steps = [
            step for step in steps
            if step.get("tool") and self.security.requires_approval(str(step["tool"]))
        ]
        supplied_approvals = approval_ids or ([approval_id] if approval_id else [])
        if sensitive_steps and len(supplied_approvals) != len(sensitive_steps):
            if task.status == "running":
                return task
            task.status = "awaiting_approval"
            task.result_summary = (
                f"Execution paused: {len(sensitive_steps)} sensitive step(s) require an exact, "
                "single-use server-side approval_id each."
            )
            self.db.commit()
            self.db.refresh(task)
            return task

        reservation_lease_seconds = getattr(execution_fence, "lease_seconds", 120)
        if execution_fence is not None:
            execution_fence()
        reservation = reserve_agent_task(
            self.db,
            task_id,
            owner_id,
            lease_seconds=reservation_lease_seconds,
            lease_expires_at=getattr(execution_fence, "lease_expires_at", None),
        )
        if reservation is None:
            current = self.get_task(task_id, owner_id=owner_id)
            if current is not None and current.status == "running":
                current.result_summary = "Task is already reserved by an active execution."
                return current
            return current
        task = self.get_task(task_id, owner_id=owner_id)
        if task is None:
            return None
        background_execution = execution_fence is not None and hasattr(execution_fence, "session_factory")
        bind_task_reservation = getattr(execution_fence, "bind_task_reservation", None)
        if callable(bind_task_reservation):
            bind_task_reservation(reservation)

        cursor: ExecutionCursor | None = None
        if background_execution:
            try:
                cursor = start_or_resume_background_execution(
                    execution_fence.session_factory,
                    task_id=task_id,
                    owner_id=owner_id,
                    reservation=reservation,
                    fence=execution_fence,
                    agent_id=definition.agent_id,
                    registry_version=definition.version,
                    definition_fingerprint=fingerprint,
                    privacy_ceiling=effective.privacy_ceiling,
                )
                execution_id = cursor.execution_id
                self.db.expire(task)
                task = self.get_task(task_id, owner_id=owner_id)
                if task is None:
                    raise PermissionError("Agent task disappeared during execution initialization.")
                steps = json.loads(task.steps_json or "[]")
            except Exception:
                if callable(bind_task_reservation):
                    bind_task_reservation(None)
                release_agent_task(self.db, reservation, preserve_status=True)
                raise
        else:
            execution_id = str(uuid4())
            job_id = getattr(execution_fence, "job_id", None)
            execution = AgentExecution(
                id=execution_id,
                owner_id=owner_id,
                agent_id=definition.agent_id,
                registry_version=definition.version,
                definition_fingerprint=fingerprint,
                privacy_ceiling=effective.privacy_ceiling,
                parent_execution_id=None,
                root_execution_id=execution_id,
                delegation_depth=0,
                task_id=task_id,
                job_id=job_id,
                status="running",
                started_at=datetime.now(timezone.utc),
            )
            self.db.add(execution)
            task.last_execution_id = execution_id
            self.db.commit()

        execution_context = AgentExecutionContext(
            owner_id=owner_id,
            agent_id=definition.agent_id,
            registry_version=definition.version,
            definition_fingerprint=fingerprint,
            parent_execution_id=None,
            task_id=task_id,
            execution_id=execution_id,
            allowed_tool_categories=effective.allowed_tool_categories,
            provider_preference=effective.provider_preference,
            preferred_model=definition.preferred_model,
            privacy_ceiling=effective.privacy_ceiling,
            context_access=definition.context_access,
        )

        checkpoint_version = cursor.version if cursor is not None else 0

        def persist_background_checkpoint(
            phase: str,
            next_step_index: int,
            active_step_id: int | None,
            *,
            task_status: str | None = None,
            requires_approval: bool | None = None,
            result_summary: str | None = None,
            execution_status: str | None = None,
            classification: str = "",
        ) -> None:
            nonlocal checkpoint_version, cursor
            assert cursor is not None
            cursor = append_background_checkpoint(
                execution_fence.session_factory,
                task_id=task_id,
                owner_id=owner_id,
                reservation=reservation,
                fence=execution_fence,
                execution_id=execution_id,
                expected_version=checkpoint_version,
                phase=phase,
                next_step_index=next_step_index,
                active_step_id=active_step_id,
                steps_json=json.dumps(steps, ensure_ascii=False),
                task_status=task_status,
                requires_approval=requires_approval,
                result_summary=result_summary,
                execution_status=execution_status,
                error_classification=classification,
            )
            checkpoint_version = cursor.version

        def finish_execution(status: str, classification: str = "") -> None:
            if background_execution:
                fail_background_execution(
                    execution_fence.session_factory,
                    execution_id=execution_id,
                    task_id=task_id,
                    owner_id=owner_id,
                    reservation=reservation,
                    fence=execution_fence,
                    classification=classification or status,
                    status=status,
                )
                return
            self.db.rollback()
            current_execution = self.db.scalar(select(AgentExecution).where(
                AgentExecution.id == execution_id,
                AgentExecution.owner_id == owner_id,
            ))
            if current_execution is not None and current_execution.status == "running":
                current_execution.status = status
                current_execution.error_classification = classification[:60]
                current_execution.completed_at = datetime.now(timezone.utc)
                self.db.commit()
        # The task snapshot is now in memory. End the read transaction before
        # job/task fence checks and tool dispatch use their own short sessions.
        self.db.commit()

        def assert_execution_ownership() -> None:
            if execution_fence is not None:
                execution_fence()
                if not callable(bind_task_reservation):
                    reservation.assert_owned(self.db)
                # Authorization reads may have opened this session's transaction.
                # Do not retain its SQLite connection across tool dispatch.
                self.db.commit()
            else:
                reservation.assert_owned(self.db)

        completed = 0
        failed = 0
        resume_index = cursor.next_step_index if cursor is not None else 0
        approval_index = sum(
            1
            for prior_step in steps[:resume_index]
            if prior_step.get("tool") and self.security.requires_approval(str(prior_step["tool"]))
        )
        try:
            assert_execution_ownership()
            for step_index in range(resume_index, len(steps)):
                step = steps[step_index]
                assert_execution_ownership()
                decision = self.security.authorize(
                    "agent_runtime",
                    resource_summary=f"agent_task:{task.id}",
                    payload={"task_id": task.id, "step_id": step.get("id")},
                    allow_daily_policy=False,
                )
                if not decision.allowed:
                    step["status"] = "cancelled"
                    if background_execution:
                        persist_background_checkpoint(
                            "terminal", step_index, int(step["id"]), task_status="cancelled",
                            requires_approval=False, result_summary=decision.reason, execution_status="cancelled",
                            classification="security_denied",
                        )
                        task.status = "cancelled"
                        task.result_summary = decision.reason
                    else:
                        task.status = "cancelled"
                        task.requires_approval = False
                        task.result_summary = decision.reason
                        task.steps_json = json.dumps(steps)
                        self.db.commit()
                        self.db.refresh(task)
                        finish_execution("cancelled", "security_denied")
                    return task

                tool = step.get("tool")
                if background_execution:
                    step["status"] = "running"
                    persist_background_checkpoint("dispatching", step_index, int(step["id"]))
                if not tool:
                    step["status"] = "completed"
                    step["output"] = {"note": "Manual / reasoning step ready for user review."}
                    completed += 1
                    if background_execution:
                        persist_background_checkpoint("step_completed", step_index + 1, None)
                    continue

                step_approval = None
                approval_context = None
                if self.security.requires_approval(str(tool)):
                    step_approval = supplied_approvals[approval_index]
                    approval_index += 1
                    approval_context = {
                        "owner_id": owner_id,
                        "agent_task_id": task.id,
                        "agent_step_id": int(step["id"]),
                    }
                exec_log = self.tools.execute(
                    tool,
                    step.get("arguments") or {},
                    approval_id=step_approval,
                    approval_context=approval_context,
                    execution_fence=assert_execution_ownership,
                    agent_context=execution_context,
                )
                # A fence failure is fail-closed even when it occurred in the last step.
                assert_execution_ownership()
                step["output"] = json.loads(exec_log.output_json or "{}")
                if exec_log.execution_status == "success":
                    step["status"] = "completed"
                    completed += 1
                else:
                    step["status"] = "failed"
                    failed += 1
                if background_execution:
                    persist_background_checkpoint("step_completed", step_index + 1, None)

            task.steps_json = json.dumps(steps)
            task.status = "completed" if failed == 0 else "failed"
            task.requires_approval = False
            task.result_summary = f"Executed {len(steps)} step(s): {completed} completed, {failed} failed."
            if background_execution:
                persist_background_checkpoint(
                    "terminal", len(steps), None, task_status=task.status,
                    requires_approval=False,
                    result_summary=task.result_summary,
                    execution_status="succeeded" if task.status == "completed" else "failed",
                    classification="" if task.status == "completed" else "agent_task_failed",
                )
            else:
                self.db.commit()
                self.db.refresh(task)
                finish_execution("succeeded" if task.status == "completed" else "failed")
            return task
        except ExecutionCancelled:
            current = self.db.get(AgentTask, task_id, populate_existing=True)
            if (
                current is not None
                and current.status == "running"
                and current.execution_owner_id == reservation.owner_id
                and current.execution_token == reservation.token
                and current.execution_generation == reservation.generation
            ):
                current.status = "cancelled"
                current.requires_approval = False
                current.result_summary = "Execution cancelled at a cooperative boundary; an already-started operation may finish."
                self.db.commit()
            finish_execution("cancelled", "execution_cancelled")
            raise
        except Exception as exc:
            finish_execution("failed", type(exc).__name__)
            raise
        finally:
            # The worker verifies the job lease again after this method returns.
            # Task ownership is valid only through the final task step and is
            # released below, so detach that callback before releasing the task.
            if callable(bind_task_reservation):
                bind_task_reservation(None)
            recoverable_fence_loss = (
                background_execution
                and execution_fence.loss_reason in {"database_error", "heartbeat_error", "checkpoint_database_error"}
                and has_safe_resume_checkpoint(
                    execution_fence.session_factory,
                    execution_id=execution_id,
                    task_id=task_id,
                    owner_id=owner_id,
                )
            )
            release_agent_task(
                self.db,
                reservation,
                preserve_status=recoverable_fence_loss,
            )
