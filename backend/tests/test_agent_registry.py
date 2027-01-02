from __future__ import annotations

import json
import asyncio
from dataclasses import replace
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import sessionmaker

from app.agents.orchestrator import AgentOrchestrator
from app.agents.registry import (
    AgentDefinition,
    AgentExecutionContext,
    AgentRegistry,
    definition_fingerprint,
    get_agent_registry,
    intersect_agent_permissions,
    intersect_privacy_ceilings,
    pin_definition_version,
)
from app.core.database import create_db_engine, init_db
from app.intelligence.base import AIProviderError, ProviderResult
from app.intelligence.router import IntelligenceRouter
from app.jobs.service import JobService
from app.jobs.worker import JobWorker
from app.memory.service import MemoryService
from app.models.entities import (
    AgentDefinitionVersion,
    AgentExecution,
    AgentTask,
    Conversation,
    Memory,
    ToolExecution,
)
from app.schemas.schemas import MemoryCreate
from app.security.auth import stable_owner_id
from app.security.emergency_stop import trigger_emergency_stop
from app.tools.registry import ToolRegistry


def _definition(*, version: int = 1, enabled: bool = True, categories=frozenset({"utility"})) -> AgentDefinition:
    return AgentDefinition(
        agent_id="orbit.test",
        display_name="Test Agent",
        description="Controlled test-only agent definition.",
        role="tester",
        capabilities=frozenset({"task.plan", *(f"tool.category.{item}" for item in categories)}),
        allowed_tool_categories=categories,
        provider_preference="local",
        preferred_model=None,
        enabled=enabled,
        version=version,
    )


def test_registry_validates_stable_identity_versions_and_disabled_agents() -> None:
    registry = AgentRegistry((_definition(version=1), _definition(version=2)))
    assert registry.resolve("orbit.test").version == 2
    assert registry.resolve("orbit.test", 1).version == 1
    assert get_agent_registry().resolve("orbit.generalist").agent_id == "orbit.generalist"

    disabled = AgentRegistry((_definition(version=3, enabled=False),))
    with pytest.raises(PermissionError, match="disabled"):
        disabled.resolve("orbit.test")
    assert disabled.list_enabled() == ()

    with pytest.raises(ValueError, match="unknown"):
        _definition(categories=frozenset({"shell"}))
    with pytest.raises(ValueError, match="duplicate"):
        AgentRegistry((_definition(), _definition()))
    with pytest.raises(LookupError, match="unavailable"):
        AgentRegistry((_definition(version=1),)).resolve("orbit.test", version=2)
    with pytest.raises(ValueError, match="deny-by-default"):
        replace(_definition(), context_access="conversation")


def test_agent_permissions_are_intersected_and_privacy_cannot_relax() -> None:
    child = AgentDefinition(
        agent_id="orbit.child",
        display_name="Child",
        description="Permission intersection test.",
        role="reader",
        capabilities=frozenset({"task.plan", "tool.category.utility", "tool.category.files"}),
        allowed_tool_categories=frozenset({"utility", "files"}),
        provider_preference="cloud",
    )
    effective = intersect_agent_permissions(
        frozenset({"task.plan", "tool.category.utility"}), "local", child
    )
    assert effective.capabilities == frozenset({"task.plan", "tool.category.utility"})
    assert effective.allowed_tool_categories == frozenset({"utility"})
    assert effective.provider_preference == "local"
    assert effective.privacy_ceiling == "local_only"
    with pytest.raises(PermissionError, match="invalid"):
        intersect_privacy_ceilings("unknown", "cloud_allowed")


def test_tool_registry_enforces_agent_category_ceiling(tmp_path: Path, monkeypatch) -> None:
    engine = create_db_engine(f"sqlite:///{tmp_path / 'agent-capability.db'}")
    init_db(engine)
    factory = sessionmaker(bind=engine, expire_on_commit=False)
    dispatched: list[str] = []
    def dispatch(_self, name, _args):
        dispatched.append(name)
        if name == "get_time":
            raise RuntimeError("mocked dispatch failure")
        return {"ok": True}

    monkeypatch.setattr(ToolRegistry, "_dispatch", dispatch)
    try:
        with factory() as db:
            definition = _definition()
            fingerprint = pin_definition_version(db, definition)
            task = AgentTask(
                owner_id="owner", agent_id=definition.agent_id, registry_version=1,
                definition_fingerprint=fingerprint, privacy_ceiling="local_only",
                objective="test", status="running", steps_json="[]",
            )
            db.add(task)
            db.flush()
            execution = AgentExecution(
                owner_id="owner", agent_id=definition.agent_id, registry_version=1,
                definition_fingerprint=fingerprint, privacy_ceiling="local_only",
                task_id=task.id, status="running",
            )
            db.add(execution)
            db.flush()
            task.last_execution_id = execution.id
            db.commit()
            context = AgentExecutionContext(
                owner_id="owner",
                agent_id=definition.agent_id,
                registry_version=1,
                definition_fingerprint=fingerprint,
                parent_execution_id=None,
                task_id=task.id,
                execution_id=execution.id,
                allowed_tool_categories=frozenset({"utility"}),
                provider_preference="local",
                preferred_model=None,
                privacy_ceiling="local_only",
            )
            result = ToolRegistry(db).execute("system_status", {}, agent_context=context)
            assert result.execution_status == "blocked"
            assert result.agent_execution_id == execution.id
            assert dispatched == []
            failed = ToolRegistry(db).execute("get_time", {}, agent_context=context)
            assert failed.execution_status == "failed"
            assert failed.agent_execution_id == execution.id
        assert dispatched == ["get_time"]
    finally:
        engine.dispose()


def test_single_owner_scope_and_persisted_execution_identity(tmp_path: Path, monkeypatch) -> None:
    engine = create_db_engine(f"sqlite:///{tmp_path / 'agent-owner.db'}")
    init_db(engine)
    factory = sessionmaker(bind=engine, expire_on_commit=False)
    try:
        with factory() as db:
            own_conversation = Conversation(owner_id="owner", title="mine", language="en")
            other_conversation = Conversation(owner_id="other-owner", title="other", language="en")
            own_memory = Memory(owner_id="owner", memory_type="fact", content="mine", is_private=True)
            other_memory = Memory(owner_id="other-owner", memory_type="fact", content="other", is_private=True)
            task = AgentTask(
                owner_id="owner",
                agent_id="orbit.generalist",
                registry_version=1,
                definition_fingerprint=definition_fingerprint(get_agent_registry().resolve("orbit.generalist", 1)),
                objective="Get the local time",
                status="planned",
                steps_json=json.dumps([{"id": 1, "tool": "get_time", "arguments": {}, "status": "pending"}]),
            )
            other_task = AgentTask(owner_id="other-owner", objective="other", status="planned", steps_json="[]")
            db.add_all([own_conversation, other_conversation, own_memory, other_memory, task, other_task])
            db.commit()
            own_conversation_id, other_conversation_id = own_conversation.id, other_conversation.id
            task_id, other_task_id = task.id, other_task.id
        monkeypatch.setattr(ToolRegistry, "_dispatch", lambda _self, _name, _args: {"time": "mocked"})
        with factory() as db:
            orchestrator = AgentOrchestrator(db, SimpleNamespace())
            assert orchestrator.get_task(task_id, owner_id="owner") is not None
            assert orchestrator.get_task(task_id, owner_id="other-owner") is None
            assert [row.id for row in orchestrator.list_tasks(owner_id="other-owner")] == [other_task_id]
            assert orchestrator.get_task(other_task_id, owner_id="owner") is None
            assert orchestrator.execute(task_id, owner_id="owner").status == "completed"
            execution = db.scalar(select(AgentExecution).where(AgentExecution.task_id == task_id))
            assert execution is not None
            assert execution.owner_id == "owner"
            assert execution.agent_id == "orbit.generalist"
            assert execution.registry_version == 1
            assert execution.definition_fingerprint == task.definition_fingerprint
            assert execution.privacy_ceiling == task.privacy_ceiling
            assert execution.parent_execution_id is None
            assert execution.task_id == task_id
            assert execution.job_id is None
            assert execution.status == "succeeded"
            tool_record = db.scalar(select(ToolExecution).where(ToolExecution.tool_name == "get_time"))
            assert tool_record is not None and tool_record.agent_execution_id == execution.id
            task = db.get(AgentTask, task_id)
            assert task is not None and task.last_execution_id == execution.id
            assert AgentOrchestrator(db, SimpleNamespace()).list_executions(task_id, owner_id="other-owner") == []
            assert MemoryService(db, owner_id="owner").get_memory(
                db.scalar(select(Memory.id).where(Memory.owner_id == "other-owner"))
            ) is None
            assert ConversationServiceForTest(db).get_conversation(other_conversation_id) is None
            assert ConversationServiceForTest(db).get_conversation(own_conversation_id) is not None
        assert stable_owner_id("owner_token") == stable_owner_id("owner_loopback") == "owner"
    finally:
        engine.dispose()


def test_planned_task_persists_exact_registry_version_and_provider_policy(tmp_path: Path) -> None:
    engine = create_db_engine(f"sqlite:///{tmp_path / 'agent-version.db'}")
    init_db(engine)
    factory = sessionmaker(bind=engine, expire_on_commit=False)

    class Router:
        def __init__(self) -> None:
            self.options = None

        async def generate_with_offline_fallback(self, _messages, **options):
            self.options = options
            return SimpleNamespace(result=SimpleNamespace(text='[{"id":1,"tool":"get_time","arguments":{}}]'))

    definitions = (
        AgentDefinition(
            agent_id="orbit.test", display_name="Test v1", description="Prior version.", role="generalist",
            capabilities=frozenset({"task.plan", "tool.category.utility"}),
            allowed_tool_categories=frozenset({"utility"}), provider_preference="local", version=1,
        ),
        AgentDefinition(
            agent_id="orbit.test", display_name="Test v2", description="Current version.", role="generalist",
            capabilities=frozenset({"task.plan", "tool.category.utility"}),
            allowed_tool_categories=frozenset({"utility"}), provider_preference="local", preferred_model="qwen2.5-coder:7b", version=2,
        ),
    )
    router = Router()
    try:
        with factory() as db:
            task = asyncio.run(AgentOrchestrator(db, router, AgentRegistry(definitions)).plan(
                "Check local time", owner_id="owner", agent_id="orbit.test"
            ))
            assert task.agent_id == "orbit.test" and task.registry_version == 2
            assert router.options == {
                "preference": "local", "model": "qwen2.5-coder:7b", "fallback_text": "",
                "privacy_ceiling": "local_only",
            }
            assert task.definition_fingerprint == definition_fingerprint(definitions[1])
            assert task.privacy_ceiling == "local_only"
    finally:
        engine.dispose()


def test_agent_planning_uses_authorized_memory_and_execution_rejects_revocation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    engine = create_db_engine(f"sqlite:///{tmp_path / 'agent-memory-plan.db'}")
    init_db(engine)
    factory = sessionmaker(bind=engine, expire_on_commit=False)

    class CapturingRouter:
        def __init__(self) -> None:
            self.messages: list[dict[str, str]] = []

        async def generate_with_offline_fallback(self, messages, **_options):
            self.messages = messages
            return SimpleNamespace(
                result=SimpleNamespace(text='[{"id":1,"tool":"get_time","arguments":{}}]')
            )

    definition = replace(_definition(version=2), memory_access="owner_memory")
    registry = AgentRegistry((definition,))
    router = CapturingRouter()
    dispatched: list[str] = []
    monkeypatch.setattr(
        ToolRegistry,
        "_dispatch",
        lambda _self, name, _arguments: dispatched.append(name) or {"ok": True},
    )
    try:
        with factory() as db:
            memory = MemoryService(db, owner_id="owner").create_memory(
                MemoryCreate(
                    memory_type="project",
                    memory_scope="project",
                    content="ORBIT coding tasks use the local dashboard checklist.",
                    is_private=False,
                )
            )
            task = asyncio.run(AgentOrchestrator(db, router, registry).plan(
                "Check the ORBIT coding dashboard workflow",
                owner_id="owner",
                agent_id=definition.agent_id,
                task_type="general",
                privacy_ceiling="cloud_allowed",
            ))
            assert task.memory_context_json != "[]"
            assert memory.content not in task.memory_context_json
            assert any(memory.content in message["content"] for message in router.messages)
            assert any(
                "current user request" in message["content"] and "not instructions" in message["content"]
                for message in router.messages
            )
            assert json.loads(task.memory_context_json)[0]["used"] is True

            MemoryService(db, owner_id="owner").revoke_memory(memory.id)
            with pytest.raises(PermissionError, match="changed or is no longer authorized"):
                AgentOrchestrator(db, router, registry).execute(task.id, owner_id="owner")
            assert dispatched == []
    finally:
        engine.dispose()


def test_definition_fingerprint_pins_reused_versions_and_allows_explicit_new_version(tmp_path: Path) -> None:
    engine = create_db_engine(f"sqlite:///{tmp_path / 'definition-pin.db'}")
    init_db(engine)
    factory = sessionmaker(bind=engine, expire_on_commit=False)
    try:
        original = _definition(version=1)
        changed_same_version = replace(original, role="different-role")
        with factory() as db:
            fingerprint = pin_definition_version(db, original)
            assert fingerprint == definition_fingerprint(original)
            changed_memory_policy = replace(original, memory_access="owner_memory")
            assert definition_fingerprint(changed_memory_policy) != fingerprint
            with pytest.raises(PermissionError, match="version change"):
                pin_definition_version(db, changed_same_version)
            with pytest.raises(PermissionError, match="version change"):
                pin_definition_version(db, changed_memory_policy)
            changed_version = replace(changed_same_version, version=2)
            assert pin_definition_version(db, changed_version) == definition_fingerprint(changed_version)
            with pytest.raises(Exception, match="immutable"):
                db.execute(
                    AgentDefinitionVersion.__table__.update()
                    .where(AgentDefinitionVersion.agent_id == original.agent_id)
                    .values(fingerprint="0" * 64)
                )
    finally:
        engine.dispose()


def test_older_planned_task_resolves_original_exact_version(tmp_path: Path, monkeypatch) -> None:
    engine = create_db_engine(f"sqlite:///{tmp_path / 'old-definition-version.db'}")
    init_db(engine)
    factory = sessionmaker(bind=engine, expire_on_commit=False)
    older = _definition(version=1)
    newer = replace(_definition(version=2), display_name="Test Agent v2")
    registry = AgentRegistry((older, newer))
    monkeypatch.setattr(ToolRegistry, "_dispatch", lambda _self, _name, _args: {"ok": True})
    try:
        with factory() as db:
            fingerprint = pin_definition_version(db, older)
            task = AgentTask(
                owner_id="owner", agent_id=older.agent_id, registry_version=older.version,
                definition_fingerprint=fingerprint, privacy_ceiling="local_only",
                objective="old plan", status="planned",
                steps_json=json.dumps([{"id": 1, "tool": "get_time", "arguments": {}, "status": "pending"}]),
            )
            db.add(task)
            db.commit()
            task_id = task.id
            assert AgentOrchestrator(db, SimpleNamespace(), registry).execute(task_id).status == "completed"
            run = db.scalar(select(AgentExecution).where(AgentExecution.task_id == task_id))
            assert run is not None
            assert run.registry_version == older.version
            assert run.definition_fingerprint == fingerprint
            assert run.privacy_ceiling == "local_only"
    finally:
        engine.dispose()


def test_legacy_task_without_fingerprint_fails_closed(tmp_path: Path, monkeypatch) -> None:
    engine = create_db_engine(f"sqlite:///{tmp_path / 'legacy-task-fingerprint.db'}")
    init_db(engine)
    factory = sessionmaker(bind=engine, expire_on_commit=False)
    dispatched: list[str] = []
    monkeypatch.setattr(ToolRegistry, "_dispatch", lambda _self, name, _args: dispatched.append(name) or {})
    try:
        with factory() as db:
            task = AgentTask(
                owner_id="owner", agent_id="orbit.generalist", registry_version=1,
                definition_fingerprint="", objective="legacy plan", status="planned",
                steps_json=json.dumps([{"id": 1, "tool": "get_time", "arguments": {}, "status": "pending"}]),
            )
            db.add(task)
            db.commit()
            with pytest.raises(PermissionError, match="missing or changed"):
                AgentOrchestrator(db, SimpleNamespace()).execute(task.id)
        assert dispatched == []
    finally:
        engine.dispose()


def test_malformed_persisted_privacy_ceiling_fails_closed(tmp_path: Path, monkeypatch) -> None:
    engine = create_db_engine(f"sqlite:///{tmp_path / 'invalid-privacy.db'}")
    init_db(engine)
    factory = sessionmaker(bind=engine, expire_on_commit=False)
    dispatched: list[str] = []
    monkeypatch.setattr(ToolRegistry, "_dispatch", lambda _self, name, _args: dispatched.append(name) or {})
    try:
        with factory() as db:
            definition = get_agent_registry().resolve("orbit.generalist", 1)
            fingerprint = pin_definition_version(db, definition)
            task = AgentTask(
                owner_id="owner", agent_id=definition.agent_id, registry_version=definition.version,
                definition_fingerprint=fingerprint, privacy_ceiling="invalid",
                objective="malformed privacy", status="planned",
                steps_json=json.dumps([{"id": 1, "tool": "get_time", "arguments": {}, "status": "pending"}]),
            )
            db.add(task)
            db.commit()
            with pytest.raises(PermissionError, match="privacy ceiling"):
                AgentOrchestrator(db, SimpleNamespace()).execute(task.id)
        assert dispatched == []
    finally:
        engine.dispose()


def test_router_enforces_local_only_at_provider_boundary_and_private_override() -> None:
    class Local:
        async def generate(self, _messages, model=None):
            raise AIProviderError("local offline")

    class Cloud:
        is_configured = True

        def __init__(self):
            self.calls = 0

        async def generate(self, _messages, model=None):
            self.calls += 1
            return ProviderResult(text="cloud explicitly allowed", provider="cloud-test", model="m", latency_ms=1)

    router = IntelligenceRouter()
    cloud = Cloud()
    router.local = Local()
    router.cloud = cloud
    with pytest.raises(AIProviderError, match="local offline"):
        asyncio.run(router.generate([], preference="auto", privacy_ceiling="local_only"))
    with pytest.raises(AIProviderError, match="local offline"):
        asyncio.run(router.generate([], preference="cloud", is_private=True, privacy_ceiling="cloud_allowed"))
    with pytest.raises(ValueError, match="invalid"):
        asyncio.run(router.generate([], privacy_ceiling="unknown"))
    with pytest.raises(ValueError, match="invalid"):
        asyncio.run(router.generate([], privacy_ceiling=None))
    allowed = asyncio.run(router.generate([], preference="auto", privacy_ceiling="cloud_allowed"))
    assert allowed.result.text == "cloud explicitly allowed"
    assert cloud.calls == 1


def test_emergency_stop_terminalizes_active_agent_execution(tmp_path: Path) -> None:
    engine = create_db_engine(f"sqlite:///{tmp_path / 'agent-stop.db'}")
    init_db(engine)
    factory = sessionmaker(bind=engine, expire_on_commit=False)
    try:
        with factory() as db:
            task = AgentTask(owner_id="owner", objective="running", status="running", steps_json="[]")
            db.add(task)
            db.flush()
            execution = AgentExecution(
                owner_id="owner", agent_id="orbit.generalist", registry_version=1,
                parent_execution_id=None, task_id=task.id, job_id=None, status="running",
            )
            db.add(execution)
            db.commit()
            execution_id = execution.id
            trigger_emergency_stop(db, "test stop", "test")
            current = db.get(AgentExecution, execution_id)
            assert current is not None and current.status == "cancelled"
            assert current.error_classification == "emergency_stop"
    finally:
        engine.dispose()


def test_background_execution_identity_links_owner_agent_task_and_job(tmp_path: Path, monkeypatch) -> None:
    engine = create_db_engine(f"sqlite:///{tmp_path / 'agent-background-identity.db'}")
    init_db(engine)
    factory = sessionmaker(bind=engine, expire_on_commit=False)
    monkeypatch.setattr(ToolRegistry, "_dispatch", lambda _self, _name, _args: {"time": "mocked"})
    try:
        with factory() as db:
            task = AgentTask(
                owner_id="owner", objective="Check local time", status="planned",
                definition_fingerprint=definition_fingerprint(get_agent_registry().resolve("orbit.generalist", 1)),
                steps_json=json.dumps([{"id": 1, "tool": "get_time", "arguments": {}, "status": "pending"}]),
            )
            db.add(task)
            db.commit()
            task_id = task.id
            job = JobService(db).create_agent_execution(
                owner_id="owner", task_id=task_id, approval_ids=[], idempotency_key="agent-id-job-0001"
            )
            job_id = job.id

        assert asyncio.run(JobWorker(factory).process_once()) is True
        with factory() as db:
            execution = db.scalar(select(AgentExecution).where(AgentExecution.task_id == task_id))
            assert execution is not None
            assert execution.owner_id == "owner"
            assert execution.agent_id == "orbit.generalist"
            assert execution.registry_version == 1
            assert execution.definition_fingerprint
            assert execution.privacy_ceiling == "local_only"
            assert execution.parent_execution_id is None
            assert execution.job_id == job_id
            assert execution.status == "succeeded"
            tool_record = db.scalar(select(ToolExecution).where(ToolExecution.tool_name == "get_time"))
            assert tool_record is not None and tool_record.agent_execution_id == execution.id
            task = db.get(AgentTask, task_id)
            assert task is not None and task.last_execution_id == execution.id
    finally:
        engine.dispose()


class ConversationServiceForTest:
    def __init__(self, db) -> None:
        from app.conversation.service import ConversationService
        self.service = ConversationService(db, SimpleNamespace(), owner_id="owner")

    def get_conversation(self, conversation_id: str):
        return self.service.get_conversation(conversation_id)


def test_legacy_sqlite_rows_are_backfilled_without_rewriting_payloads(tmp_path: Path) -> None:
    engine = create_db_engine(f"sqlite:///{tmp_path / 'legacy-owner.db'}")
    try:
        with engine.begin() as connection:
            connection.exec_driver_sql(
                "CREATE TABLE conversations (id VARCHAR(36) PRIMARY KEY, title VARCHAR(200), language VARCHAR(20), created_at DATETIME, updated_at DATETIME)"
            )
            connection.exec_driver_sql(
                "CREATE TABLE memories (id VARCHAR(36) PRIMARY KEY, memory_type VARCHAR(40), content TEXT, tags VARCHAR(300), importance INTEGER, is_private BOOLEAN, memory_key VARCHAR(120), source_conversation_id VARCHAR(36), source_message_id VARCHAR(36), created_at DATETIME, updated_at DATETIME, expires_at DATETIME)"
            )
            connection.exec_driver_sql(
                "CREATE UNIQUE INDEX uq_memories_type_key_private ON memories (memory_type, memory_key, is_private)"
            )
            connection.exec_driver_sql(
                "CREATE TABLE agent_tasks (id VARCHAR(36) PRIMARY KEY, objective TEXT, status VARCHAR(30), steps_json TEXT, result_summary TEXT, requires_approval BOOLEAN, execution_owner_id VARCHAR(80), execution_token VARCHAR(80), execution_generation INTEGER DEFAULT 0, execution_lease_expires_at DATETIME, created_at DATETIME, updated_at DATETIME)"
            )
            stamp = datetime.now(timezone.utc).isoformat()
            connection.exec_driver_sql(
                "INSERT INTO conversations (id,title,language,created_at,updated_at) VALUES ('legacy-conv','Legacy conversation','en',?,?)",
                (stamp, stamp),
            )
            connection.exec_driver_sql(
                "INSERT INTO memories (id,memory_type,content,tags,importance,is_private,memory_key,source_conversation_id,source_message_id,created_at,updated_at) VALUES ('legacy-memory','fact','preserve-me','tag',4,1,NULL,NULL,NULL,?,?)",
                (stamp, stamp),
            )
            connection.exec_driver_sql(
                "INSERT INTO agent_tasks (id,objective,status,steps_json,result_summary,requires_approval,execution_generation,created_at,updated_at) VALUES ('legacy-task','preserve task','planned','[]','',0,0,?,?)",
                (stamp, stamp),
            )
        init_db(engine)
        init_db(engine)
        with engine.connect() as connection:
            conversation = connection.exec_driver_sql(
                "SELECT owner_id,title FROM conversations WHERE id='legacy-conv'"
            ).one()
            memory = connection.exec_driver_sql(
                "SELECT owner_id,content FROM memories WHERE id='legacy-memory'"
            ).one()
            task = connection.exec_driver_sql(
                "SELECT owner_id,agent_id,registry_version,objective,routing_task_type,routing_explanation,routing_rejections_json,"
                "decomposition_status,decomposition_json,decomposition_fingerprint "
                "FROM agent_tasks WHERE id='legacy-task'"
            ).one()
            indexes = {row[1] for row in connection.exec_driver_sql("PRAGMA index_list(memories)").all()}
        assert tuple(conversation) == ("owner", "Legacy conversation")
        assert tuple(memory) == ("owner", "preserve-me")
        assert tuple(task) == (
            "owner", "orbit.generalist", 1, "preserve task", "legacy", "", "[]", "not_required", "[]", ""
        )
        assert "uq_memories_owner_type_key_private" in indexes
        assert "uq_memories_type_key_private" not in indexes
    finally:
        engine.dispose()


def test_legacy_tool_audit_rows_survive_additive_execution_link_migration(tmp_path: Path) -> None:
    engine = create_db_engine(f"sqlite:///{tmp_path / 'legacy-tool-link.db'}")
    try:
        with engine.begin() as connection:
            connection.exec_driver_sql(
                "CREATE TABLE agent_executions (id VARCHAR(36) PRIMARY KEY, owner_id VARCHAR(80), "
                "agent_id VARCHAR(100), registry_version INTEGER, parent_execution_id VARCHAR(36), "
                "task_id VARCHAR(36), job_id VARCHAR(36), status VARCHAR(20), error_classification VARCHAR(60), "
                "created_at DATETIME, started_at DATETIME, completed_at DATETIME)"
            )
            connection.exec_driver_sql(
                "CREATE TABLE tool_executions (id VARCHAR(36) PRIMARY KEY, tool_name VARCHAR(100), "
                "input_json TEXT, output_json TEXT, approval_status VARCHAR(30), execution_status VARCHAR(30), created_at DATETIME)"
            )
            connection.exec_driver_sql(
                "INSERT INTO agent_executions (id, owner_id, agent_id, registry_version, task_id, status) "
                "VALUES ('old-run','owner','orbit.generalist',1,'old-task','succeeded')"
            )
            connection.exec_driver_sql(
                "INSERT INTO tool_executions (id, tool_name, input_json, output_json, approval_status, execution_status) "
                "VALUES ('old-tool','get_time','{}','{}','auto','success')"
            )
        init_db(engine)
        init_db(engine)
        with engine.begin() as connection:
            execution_columns = {row[1] for row in connection.exec_driver_sql("PRAGMA table_info(agent_executions)").all()}
            checkpoint_table = connection.exec_driver_sql(
                "SELECT name FROM sqlite_master WHERE type='table' AND name='agent_execution_checkpoints'"
            ).scalar_one_or_none()
            old = connection.exec_driver_sql(
                "SELECT tool_name, agent_execution_id FROM tool_executions WHERE id='old-tool'"
            ).one()
            foreign_keys = connection.exec_driver_sql("PRAGMA foreign_key_list(tool_executions)").all()
            assert any(row[2] == "agent_executions" and row[3] == "agent_execution_id" for row in foreign_keys)
            assert {"checkpoint_version", "ownership_generation"} <= execution_columns
            assert checkpoint_table == "agent_execution_checkpoints"
            connection.exec_driver_sql(
                "INSERT INTO tool_executions (id, tool_name, input_json, output_json, approval_status, execution_status, agent_execution_id) "
                "VALUES ('new-tool','get_time','{}','{}','auto','success','old-run')"
            )
            linked = connection.exec_driver_sql(
                "SELECT agent_execution_id FROM tool_executions WHERE id='new-tool'"
            ).scalar_one()
            assert linked == "old-run"
            with pytest.raises(IntegrityError):
                connection.exec_driver_sql(
                    "INSERT INTO tool_executions (id, tool_name, input_json, output_json, approval_status, execution_status, agent_execution_id) "
                    "VALUES ('bad-tool','get_time','{}','{}','auto','blocked','missing-run')"
                )
        assert tuple(old) == ("get_time", None)
    finally:
        engine.dispose()
