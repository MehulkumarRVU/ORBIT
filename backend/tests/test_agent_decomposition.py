from __future__ import annotations

import asyncio
import json
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

import pytest
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import sessionmaker

from app.agents.decomposition import (
    TaskDecompositionError,
    build_decomposition_plan,
    should_decompose,
)
from app.agents.orchestrator import AgentOrchestrator
from app.agents.registry import (
    KNOWN_CAPABILITIES,
    AgentRegistry,
    EffectiveAgentPermissions,
    get_agent_registry,
    intersect_agent_permissions,
    pin_definition_version,
)
from app.core.database import create_db_engine, init_db
from app.models.entities import (
    AgentDelegation,
    AgentDefinitionVersion,
    AgentExecution,
    AgentTask,
    BackgroundJob,
)
from app.security.emergency_stop import trigger_emergency_stop


def _db(tmp_path: Path):
    engine = create_db_engine(f"sqlite:///{tmp_path / 'decomposition.db'}")
    init_db(engine)
    return engine, sessionmaker(bind=engine, expire_on_commit=False)


def _proposal() -> str:
    return json.dumps([
        {
            "id": "research",
            "description": "Research the relevant project files and summarize current behavior.",
            "required_capabilities": ["tool.category.files"],
            "task_type": "research",
            "depends_on": [],
            "expected_output": "A concise findings summary.",
        },
        {
            "id": "implement",
            "description": "Implement the approved code change based on the findings.",
            "required_capabilities": ["tool.category.developer"],
            "task_type": "coding",
            "depends_on": ["research"],
            "expected_output": "A bounded source change with a summary.",
        },
        {
            "id": "verify",
            "description": "Run relevant regression tests and report their actual results.",
            "required_capabilities": ["tool.category.developer"],
            "task_type": "coding",
            "depends_on": ["implement"],
            "expected_output": "Test command output and exit status.",
        },
    ])


def _root_permissions():
    root = get_agent_registry().resolve("orbit.generalist")
    permissions = intersect_agent_permissions(
        KNOWN_CAPABILITIES, "auto", root, parent_privacy_ceiling="local_only"
    )
    return root, permissions


def test_complexity_detector_leaves_simple_request_undivided() -> None:
    assert should_decompose("Check local system status.") is False
    assert should_decompose("What time is it?") is False
    assert should_decompose("Research the current API, then implement a fix and finally run regression tests.") is True
    assert should_decompose("- inspect source\n- update code\n- run tests") is True


@pytest.mark.parametrize(
    ("mutate", "message"),
    [
        (lambda items: [items[0]], "2-3 tasks"),
        (lambda items: [items[0], items[1], dict(items[2], id=items[0]["id"])], "IDs must be unique"),
        (lambda items: [dict(items[0], depends_on=["missing"]), *items[1:]], "unknown dependency"),
        (lambda items: [dict(items[0], depends_on=[items[0]["id"]]), *items[1:]], "cannot depend on itself"),
        (
            lambda items: [dict(items[0], depends_on=["verify"]), *items[1:]],
            "contain a cycle",
        ),
        (lambda items: items + [dict(items[0], id="four"), dict(items[1], id="five"), dict(items[2], id="six")], "2-3 tasks"),
        (
            lambda items: [dict(items[0], required_capabilities=["tool.category.shell"]), *items[1:]],
            "unsupported capability",
        ),
        (
            lambda items: [dict(items[0], description="Use password=supersecretvalue during setup."), *items[1:]],
            "credential-like content",
        ),
    ],
)
def test_invalid_decomposition_is_rejected(mutate, message: str) -> None:
    items = json.loads(_proposal())
    with pytest.raises(TaskDecompositionError, match=message):
        build_decomposition_plan(
            SimpleNamespace(), get_agent_registry(), raw_text=json.dumps(mutate(items)),
            owner_id="owner", root_task_id="root-task", root_definition=_root_permissions()[0],
            root_permissions=_root_permissions()[1],
        )


def test_valid_plan_is_deterministic_topological_and_respects_parent_privacy(tmp_path: Path) -> None:
    engine, factory = _db(tmp_path)
    root, permissions = _root_permissions()
    try:
        with factory() as db:
            first, first_fingerprint = build_decomposition_plan(
                db, get_agent_registry(), raw_text=_proposal(), owner_id="owner-a", root_task_id="root-a",
                root_definition=root, root_permissions=permissions,
            )
            second, second_fingerprint = build_decomposition_plan(
                db, get_agent_registry(), raw_text=_proposal(), owner_id="owner-a", root_task_id="root-a",
                root_definition=root, root_permissions=permissions,
            )
            assert first == second
            assert first_fingerprint == second_fingerprint
            assert [item["execution_order"] for item in first["tasks"]] == [1, 2, 3]
            tasks = first["tasks"]
            assert tasks[1]["depends_on"] == [tasks[0]["id"]]
            assert tasks[2]["depends_on"] == [tasks[1]["id"]]
            assert [item["assigned_agent"]["agent_id"] for item in tasks] == [
                "orbit.researcher", "orbit.developer", "orbit.developer"
            ]
            assert all(item["assigned_agent"]["privacy_ceiling"] == "local_only" for item in tasks)
            assert first["owner_id"] == "owner-a"
            assert first["root_task_id"] == "root-a"
    finally:
        engine.dispose()


def test_subtask_cannot_exceed_root_capability_ceiling(tmp_path: Path) -> None:
    engine, factory = _db(tmp_path)
    developer = get_agent_registry().resolve("orbit.developer")
    permissions = intersect_agent_permissions(
        KNOWN_CAPABILITIES, "auto", developer, parent_privacy_ceiling="local_only"
    )
    proposal = json.dumps([
        {"id": "one", "description": "Inspect desktop window state", "required_capabilities": ["tool.category.desktop"],
         "task_type": "desktop", "depends_on": [], "expected_output": "Window state summary."},
        {"id": "two", "description": "Check a desktop dialog", "required_capabilities": ["tool.category.desktop"],
         "task_type": "desktop", "depends_on": ["one"], "expected_output": "Dialog summary."},
    ])
    try:
        with factory() as db:
            with pytest.raises(TaskDecompositionError, match="could not be safely routed"):
                build_decomposition_plan(
                    db, get_agent_registry(), raw_text=proposal, owner_id="owner", root_task_id="root",
                    root_definition=developer, root_permissions=permissions,
                )
    finally:
        engine.dispose()


def test_internal_builder_rejects_forged_root_permission_ceiling(tmp_path: Path) -> None:
    engine, factory = _db(tmp_path)
    root = get_agent_registry().resolve("orbit.researcher")
    forged = EffectiveAgentPermissions(
        capabilities=KNOWN_CAPABILITIES,
        allowed_tool_categories=frozenset({"system", "desktop", "files", "developer", "utility"}),
        provider_preference="auto",
        privacy_ceiling="cloud_allowed",
    )
    try:
        with factory() as db:
            with pytest.raises(TaskDecompositionError, match="Root permissions do not match"):
                build_decomposition_plan(
                    db, get_agent_registry(), raw_text=_proposal(), owner_id="owner", root_task_id="root",
                    root_definition=root, root_permissions=forged,
                )
    finally:
        engine.dispose()


def test_stale_registry_fingerprint_rejects_subtask_assignment(tmp_path: Path) -> None:
    engine, factory = _db(tmp_path)
    root, permissions = _root_permissions()
    try:
        with factory() as db:
            original = get_agent_registry().resolve("orbit.researcher")
            pin_definition_version(db, original)
            changed = replace(original, task_specializations=frozenset({"coding"}))
            registry = AgentRegistry((changed, get_agent_registry().resolve("orbit.developer")))
            with pytest.raises(TaskDecompositionError, match="could not be safely routed"):
                build_decomposition_plan(
                    db, registry, raw_text=_proposal(), owner_id="owner", root_task_id="root",
                    root_definition=root, root_permissions=permissions,
                )
    finally:
        engine.dispose()


def test_complex_orchestrator_persists_proposal_without_creating_children(tmp_path: Path) -> None:
    engine, factory = _db(tmp_path)

    class Router:
        def __init__(self) -> None:
            self.calls: list[dict[str, object]] = []

        async def generate_with_offline_fallback(self, messages, **options):
            self.calls.append(options)
            if len(self.calls) == 1:
                content = "[]"
            else:
                content = _proposal()
            return SimpleNamespace(result=SimpleNamespace(text=content))

    router = Router()
    objective = "Research the current API, then implement a fix and finally run regression tests."
    try:
        with factory() as db:
            task = asyncio.run(AgentOrchestrator(db, router).plan(
                objective, owner_id="decomp-owner", agent_id=None, task_type="auto", privacy_ceiling="local_only"
            ))
            assert task.decomposition_status == "proposed"
            assert task.routing_task_type == "general"
            assert task.owner_id == "decomp-owner"
            plan = json.loads(task.decomposition_json)
            assert plan["status"] == "proposed"
            assert plan["owner_id"] == "decomp-owner"
            assert plan["root_task_id"] == task.id
            assert plan["plan_fingerprint"] == task.decomposition_fingerprint
            assert [item["execution_order"] for item in plan["tasks"]] == [1, 2, 3]
            assert db.scalar(select(AgentTask.id).where(AgentTask.id != task.id)) is None
            assert db.scalar(select(AgentExecution.id)) is None
            assert db.scalar(select(BackgroundJob.id)) is None
            assert db.scalar(select(AgentDelegation.id)) is None
            assert AgentOrchestrator(db, router).get_task(task.id, owner_id="other-owner") is None
        assert len(router.calls) == 2
        assert all(call["privacy_ceiling"] == "local_only" for call in router.calls)
        assert all(call["preference"] == "local" for call in router.calls)
    finally:
        engine.dispose()


def test_simple_orchestrator_request_does_not_call_decomposer(tmp_path: Path) -> None:
    engine, factory = _db(tmp_path)

    class Router:
        def __init__(self) -> None:
            self.calls = 0

        async def generate_with_offline_fallback(self, _messages, **_options):
            self.calls += 1
            return SimpleNamespace(result=SimpleNamespace(text="[]"))

    router = Router()
    try:
        with factory() as db:
            task = asyncio.run(AgentOrchestrator(db, router).plan("Check local system status."))
            assert task.decomposition_status == "not_required"
            assert task.decomposition_json == "[]"
            assert task.decomposition_fingerprint == ""
        assert router.calls == 1
    finally:
        engine.dispose()


def test_task_insert_failure_rolls_back_new_subtask_definition_pins(tmp_path: Path) -> None:
    engine, factory = _db(tmp_path)
    # The generalist has no preferred model; distinguish the two planner calls by count.
    class SequencedRouter:
        def __init__(self) -> None:
            self.calls = 0

        async def generate_with_offline_fallback(self, _messages, **_options):
            self.calls += 1
            return SimpleNamespace(result=SimpleNamespace(text="[]" if self.calls == 1 else _proposal()))

    try:
        with factory() as db:
            db.connection().exec_driver_sql(
                "CREATE TRIGGER reject_proposed_task BEFORE INSERT ON agent_tasks "
                "WHEN NEW.decomposition_status = 'proposed' "
                "BEGIN SELECT RAISE(ABORT, 'injected task persistence failure'); END"
            )
            with pytest.raises(IntegrityError, match="injected task persistence failure"):
                asyncio.run(AgentOrchestrator(db, SequencedRouter()).plan(
                    "Research the current API, then implement a fix and finally run regression tests.",
                    owner_id="owner", agent_id=None, task_type="auto", privacy_ceiling="local_only",
                ))
            db.rollback()
            pinned_ids = set(db.scalars(select(AgentDefinitionVersion.agent_id)).all())
            assert pinned_ids == {"orbit.coordinator"}
            assert db.scalar(select(AgentTask.id)) is None
    finally:
        engine.dispose()


def test_emergency_stop_blocks_decomposition_before_provider_dispatch(tmp_path: Path) -> None:
    engine, factory = _db(tmp_path)

    class Router:
        calls = 0

        async def generate_with_offline_fallback(self, _messages, **_options):
            self.calls += 1
            return SimpleNamespace(result=SimpleNamespace(text=_proposal()))

    router = Router()
    try:
        with factory() as db:
            trigger_emergency_stop(db, "test stop", "test")
            task = asyncio.run(AgentOrchestrator(db, router).plan(
                "Research the current API, then implement a fix and finally run regression tests.",
                owner_id="owner", agent_id=None, task_type="auto", privacy_ceiling="local_only",
            ))
            assert task.status == "cancelled"
            assert task.decomposition_status == "not_required"
            assert db.scalar(select(AgentDelegation.id)) is None
            assert db.scalar(select(BackgroundJob.id)) is None
        assert router.calls == 0
    finally:
        engine.dispose()
