from __future__ import annotations

import json
import re
from typing import Any

from sqlalchemy import desc, select
from sqlalchemy.orm import Session

from app.intelligence.router import IntelligenceRouter
from app.models.entities import AgentTask
from app.security.authority import SecurityAuthority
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
    def __init__(self, db: Session, router: IntelligenceRouter) -> None:
        self.db = db
        self.router = router
        self.tools = ToolRegistry(db)
        self.security = SecurityAuthority(db)

    def list_tasks(self, limit: int = 50) -> list[AgentTask]:
        return list(
            self.db.scalars(
                select(AgentTask).order_by(desc(AgentTask.created_at)).limit(limit)
            ).all()
        )

    def get_task(self, task_id: str) -> AgentTask | None:
        return self.db.get(AgentTask, task_id)

    async def plan(self, objective: str) -> AgentTask:
        decision = self.security.authorize(
            "agent_runtime",
            resource_summary="agent_plan",
            payload={"objective": objective.strip()},
            allow_daily_policy=False,
        )
        if not decision.allowed:
            safe_objective = "[redacted: sensitive objective blocked]" if decision.zone == "red" else objective.strip()
            task = AgentTask(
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

        allowed_tool_names = [t.name for t in self.tools.list_tools()]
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
            preference="auto",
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
    ) -> AgentTask | None:
        _ = approved  # Caller-supplied boolean is never trusted for sensitive execution.
        task = self.get_task(task_id)
        if not task:
            return None

        if task.status == "cancelled":
            return task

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
            task.status = "awaiting_approval"
            task.result_summary = (
                f"Execution paused: {len(sensitive_steps)} sensitive step(s) require an exact, "
                "single-use server-side approval_id each."
            )
            self.db.commit()
            self.db.refresh(task)
            return task

        task.status = "running"
        completed = 0
        failed = 0
        approval_index = 0

        for step in steps:
            decision = self.security.authorize(
                "agent_runtime",
                resource_summary=f"agent_task:{task.id}",
                payload={"task_id": task.id, "step_id": step.get("id")},
                allow_daily_policy=False,
            )
            if not decision.allowed:
                step["status"] = "cancelled"
                task.status = "cancelled"
                task.requires_approval = False
                task.result_summary = decision.reason
                task.steps_json = json.dumps(steps)
                self.db.commit()
                self.db.refresh(task)
                return task

            tool = step.get("tool")
            if not tool:
                step["status"] = "completed"
                step["output"] = {"note": "Manual / reasoning step ready for user review."}
                completed += 1
                continue

            step_approval = None
            if self.security.requires_approval(str(tool)):
                step_approval = supplied_approvals[approval_index]
                approval_index += 1
            exec_log = self.tools.execute(
                tool,
                step.get("arguments") or {},
                approval_id=step_approval,
            )
            step["output"] = json.loads(exec_log.output_json or "{}")
            if exec_log.execution_status == "success":
                step["status"] = "completed"
                completed += 1
            else:
                step["status"] = "failed"
                failed += 1

        task.steps_json = json.dumps(steps)
        task.status = "completed" if failed == 0 else "failed"
        task.requires_approval = False
        task.result_summary = f"Executed {len(steps)} step(s): {completed} completed, {failed} failed."
        self.db.commit()
        self.db.refresh(task)
        return task
