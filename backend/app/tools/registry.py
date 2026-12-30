from __future__ import annotations

import json
import platform
import shutil
from datetime import datetime, timezone
from pathlib import Path
from collections.abc import Callable
from typing import Any

import psutil
from sqlalchemy import desc, select
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.agents.registry import AgentExecutionContext
from app.models.entities import AgentDefinitionVersion, AgentExecution, AgentTask, ToolExecution
from app.schemas.schemas import ToolSpec
from app.security.authority import SecurityAuthority
from app.tools.execution_fence import ExecutionFence, ExecutionFenceLost
from app.tools.application_launcher import launch_application, list_allowed_apps

TOOL_SPECS: list[ToolSpec] = [
    ToolSpec(
        name="system_status",
        description="Read live CPU, RAM, disk, and OS telemetry.",
        category="system",
        requires_approval=False,
        parameters={},
    ),
    ToolSpec(
        name="list_allowed_apps",
        description="List applications permitted by ORBIT's security allowlist.",
        category="desktop",
        requires_approval=False,
        parameters={},
    ),
    ToolSpec(
        name="launch_app",
        description="Launch an allowlisted Windows application (requires approval).",
        category="desktop",
        requires_approval=True,
        parameters={"app_name": "Key from allowlist, e.g. vscode, notepad, explorer, calculator"},
    ),
    ToolSpec(
        name="search_files",
        description="Search for files by name within approved directories.",
        category="files",
        requires_approval=False,
        parameters={"query": "Filename substring", "directory": "Optional directory inside allowed paths"},
    ),
    ToolSpec(
        name="analyze_project",
        description="Inspect a project directory for language mix, size, and missing engineering files.",
        category="developer",
        requires_approval=False,
        parameters={"directory": "Path inside approved directories"},
    ),
    ToolSpec(
        name="get_time",
        description="Return current local & UTC date/time.",
        category="utility",
        requires_approval=False,
        parameters={},
    ),
]


def _is_path_allowed(target: Path, allowed_roots: list[Path]) -> bool:
    try:
        resolved = target.expanduser().resolve()
    except Exception:
        return False
    for root in allowed_roots:
        try:
            resolved.relative_to(root.expanduser().resolve())
            return True
        except ValueError:
            continue
    return False


class ToolRegistry:
    def __init__(self, db: Session) -> None:
        self.db = db
        self.settings = get_settings()
        self.security = SecurityAuthority(db)

    def list_tools(self) -> list[ToolSpec]:
        return TOOL_SPECS

    def list_history(self, limit: int = 50) -> list[ToolExecution]:
        return list(
            self.db.scalars(
                select(ToolExecution).order_by(desc(ToolExecution.created_at)).limit(limit)
            ).all()
        )

    def _record(
        self,
        tool_name: str,
        args: dict[str, Any],
        output: dict[str, Any],
        approval_status: str,
        execution_status: str,
        agent_execution_id: str | None = None,
    ) -> ToolExecution:
        safe_args = self.security.sanitize_audit_payload(args)
        safe_output = self.security.sanitize_audit_payload(output)
        entry = ToolExecution(
            tool_name=self.security.sanitize_audit_text(tool_name),
            input_json=json.dumps(safe_args, default=str),
            output_json=json.dumps(safe_output, default=str),
            approval_status=approval_status,
            execution_status=execution_status,
            agent_execution_id=agent_execution_id,
        )
        self.db.add(entry)
        self.db.commit()
        self.db.refresh(entry)
        return entry

    def execute(
        self,
        tool_name: str,
        arguments: dict[str, Any],
        approved: bool = False,  # Ignored for Yellow/Red Zone enforcement; server approval_id required.
        approval_id: str | None = None,
        approval_context: dict[str, str | int] | None = None,
        execution_fence: ExecutionFence | None = None,
        agent_context: AgentExecutionContext | None = None,
    ) -> ToolExecution:
        _ = approved  # Explicitly never trust caller-supplied boolean for sensitive actions.

        agent_execution_id: str | None = None
        if agent_context is not None:
            execution = self.db.scalar(
                select(AgentExecution).where(
                    AgentExecution.id == agent_context.execution_id,
                    AgentExecution.owner_id == agent_context.owner_id,
                    AgentExecution.agent_id == agent_context.agent_id,
                    AgentExecution.registry_version == agent_context.registry_version,
                    AgentExecution.definition_fingerprint == agent_context.definition_fingerprint,
                    AgentExecution.privacy_ceiling == agent_context.privacy_ceiling,
                    AgentExecution.task_id == agent_context.task_id,
                )
            )
            task_is_current = self.db.scalar(
                select(AgentTask).where(
                    AgentTask.id == agent_context.task_id,
                    AgentTask.owner_id == agent_context.owner_id,
                    AgentTask.agent_id == agent_context.agent_id,
                    AgentTask.registry_version == agent_context.registry_version,
                    AgentTask.definition_fingerprint == agent_context.definition_fingerprint,
                    AgentTask.privacy_ceiling == agent_context.privacy_ceiling,
                    AgentTask.last_execution_id == agent_context.execution_id,
                )
            )
            if execution is None:
                return self._record(
                    tool_name,
                    arguments,
                    {"error": "Agent execution identity is missing, stale, or invalid."},
                    approval_status="denied",
                    execution_status="blocked",
                )
            agent_execution_id = execution.id
            if task_is_current is None:
                return self._record(
                    tool_name,
                    arguments,
                    {"error": "Agent task identity is stale or unavailable."},
                    approval_status="denied",
                    execution_status="blocked",
                    agent_execution_id=agent_execution_id,
                )
            if execution.status != "running" or task_is_current.status != "running":
                return self._record(
                    tool_name,
                    arguments,
                    {"error": "Agent execution is no longer active."},
                    approval_status="denied",
                    execution_status="blocked",
                    agent_execution_id=agent_execution_id,
                )
            pinned = self.db.get(
                AgentDefinitionVersion,
                (agent_context.agent_id, agent_context.registry_version),
            )
            try:
                pinned_categories = frozenset(
                    json.loads(pinned.definition_json)["allowed_tool_categories"]
                ) if pinned is not None and pinned.fingerprint == agent_context.definition_fingerprint else frozenset()
            except (KeyError, TypeError, json.JSONDecodeError):
                pinned_categories = frozenset()
            if (
                agent_context.context_access != "none"
                or agent_context.privacy_ceiling not in {"local_only", "cloud_allowed"}
                or not agent_context.allowed_tool_categories <= pinned_categories
            ):
                return self._record(
                    tool_name,
                    arguments,
                    {"error": "Agent execution permissions or privacy ceiling are invalid."},
                    approval_status="denied",
                    execution_status="blocked",
                    agent_execution_id=agent_execution_id,
                )

        def record(
            output: dict[str, Any],
            approval_status: str,
            execution_status: str,
        ) -> ToolExecution:
            return self._record(
                tool_name,
                arguments,
                output,
                approval_status=approval_status,
                execution_status=execution_status,
                agent_execution_id=agent_execution_id,
            )

        if execution_fence is not None:
            try:
                execution_fence()
            except ExecutionFenceLost:
                return record(
                    {"error": "Execution ownership was lost before authorization."},
                    approval_status="denied",
                    execution_status="blocked",
                )

        # Global Emergency Stop and Zone enforcement always run first via SecurityAuthority.
        spec = next((t for t in TOOL_SPECS if t.name == tool_name), None)
        if spec is None:
            decision = self.security.authorize(
                tool_name,
                resource_summary=f"tool:{tool_name}",
                payload=arguments,
                approval_id=approval_id,
                allow_daily_policy=False,
            )
            return record(
                {"error": decision.reason},
                approval_status=decision.approval_status,
                execution_status="blocked",
            )

        if agent_context is not None and spec.category not in agent_context.allowed_tool_categories:
            return record(
                {"error": "Agent capability policy does not permit this tool category."},
                approval_status="denied",
                execution_status="blocked",
            )

        decision = self.security.authorize(
            tool_name,
            resource_summary=f"tool:{tool_name}",
            payload=arguments,
            approval_id=approval_id,
            allow_daily_policy=True,
            approval_context=approval_context,
        )
        if not decision.allowed:
            return record(
                {"error": decision.reason},
                approval_status=decision.approval_status,
                execution_status="blocked",
            )

        try:
            if execution_fence is not None:
                execution_fence()
            result = self._dispatch(tool_name, arguments)
            return record(
                result,
                approval_status=decision.approval_status,
                execution_status="success",
            )
        except ExecutionFenceLost:
            return record(
                {"error": "Execution ownership was lost before dispatch."},
                approval_status="denied",
                execution_status="blocked",
            )
        except Exception as exc:
            return record(
                {"error": str(exc)},
                approval_status=decision.approval_status,
                execution_status="failed",
            )

    def _dispatch(self, tool_name: str, args: dict[str, Any]) -> dict[str, Any]:
        if tool_name == "system_status":
            vm = psutil.virtual_memory()
            disk = shutil.disk_usage(Path.home().anchor or ".")
            return {
                "os": f"{platform.system()} {platform.release()}",
                "cpu_percent": psutil.cpu_percent(interval=0.1),
                "cpu_cores": psutil.cpu_count(logical=True) or 1,
                "ram_used_gb": round(vm.used / (1024**3), 2),
                "ram_total_gb": round(vm.total / (1024**3), 2),
                "ram_percent": vm.percent,
                "disk_free_gb": round(disk.free / (1024**3), 2),
            }

        if tool_name == "list_allowed_apps":
            return {"allowed_apps": list_allowed_apps()}

        if tool_name == "launch_app":
            app_name = str(args.get("app_name", ""))
            return launch_application(app_name)

        if tool_name == "get_time":
            now_local = datetime.now().astimezone()
            now_utc = datetime.now(timezone.utc)
            return {
                "local": now_local.isoformat(),
                "utc": now_utc.isoformat(),
            }

        if tool_name == "search_files":
            query = str(args.get("query", "")).strip().lower()
            raw_dir = str(args.get("directory", "")).strip()
            allowed = self.settings.allowed_path_list
            base = Path(raw_dir) if raw_dir else allowed[0]
            if not _is_path_allowed(base, allowed):
                raise PermissionError(f"Directory '{base}' is outside approved ORBIT paths.")
            if not base.exists():
                raise FileNotFoundError(f"Directory '{base}' does not exist.")
            matches: list[str] = []
            for p in base.rglob("*"):
                if any(part in {".git", "node_modules", ".venv", "target", "__pycache__"} for part in p.parts):
                    continue
                if query in p.name.lower():
                    matches.append(str(p))
                    if len(matches) >= 40:
                        break
            return {"directory": str(base), "query": query, "matches": matches}

        if tool_name == "analyze_project":
            raw_dir = str(args.get("directory", "")).strip()
            allowed = self.settings.allowed_path_list
            base = Path(raw_dir) if raw_dir else allowed[0]
            if not _is_path_allowed(base, allowed):
                raise PermissionError(f"Directory '{base}' is outside approved ORBIT paths.")
            if not base.exists():
                raise FileNotFoundError(f"Directory '{base}' does not exist.")
            ext_counts: dict[str, int] = {}
            total_files = 0
            for p in base.rglob("*"):
                if not p.is_file():
                    continue
                if any(part in {".git", "node_modules", ".venv", "target", "__pycache__", "dist"} for part in p.parts):
                    continue
                total_files += 1
                ext = p.suffix.lower() or "(no ext)"
                ext_counts[ext] = ext_counts.get(ext, 0) + 1
            checks = {
                "has_readme": (base / "README.md").exists(),
                "has_gitignore": (base / ".gitignore").exists(),
                "has_git": (base / ".git").exists(),
                "has_tests": (base / "tests").exists() or (base / "backend" / "tests").exists(),
            }
            top_exts = dict(sorted(ext_counts.items(), key=lambda kv: kv[1], reverse=True)[:10])
            return {
                "directory": str(base),
                "total_files": total_files,
                "top_extensions": top_exts,
                "health_checks": checks,
            }

        raise ValueError(f"Unhandled tool: {tool_name}")
