from __future__ import annotations

import asyncio
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

import pytest
from sqlalchemy.orm import sessionmaker

from app.agents.orchestrator import AgentOrchestrator
from app.agents.registry import AgentDefinition, AgentRegistry, definition_fingerprint, get_agent_registry
from app.agents.routing import AgentRoutingError, classify_task_type, route_agent
from app.core.database import create_db_engine, init_db
from app.models.entities import AgentDefinitionVersion


def _agent(
    agent_id: str,
    *,
    categories: frozenset[str],
    specialization: str | None = None,
    provider: str = "local",
    enabled: bool = True,
    version: int = 1,
) -> AgentDefinition:
    return AgentDefinition(
        agent_id=agent_id,
        display_name=agent_id,
        description="Routing test definition.",
        role="test_specialist",
        capabilities=frozenset({"task.plan", *(f"tool.category.{item}" for item in categories)}),
        allowed_tool_categories=categories,
        provider_preference=provider,  # type: ignore[arg-type]
        enabled=enabled,
        version=version,
        task_specializations=frozenset({specialization}) if specialization else frozenset(),
    )


def _db(tmp_path: Path):
    engine = create_db_engine(f"sqlite:///{tmp_path / 'routing.db'}")
    init_db(engine)
    return engine, sessionmaker(bind=engine, expire_on_commit=False)


def test_auto_routing_is_deterministic_and_selects_matching_specialist(tmp_path: Path) -> None:
    engine, factory = _db(tmp_path)
    try:
        registry = get_agent_registry()
        with factory() as db:
            first = route_agent(db, registry, objective="Debug this Python code", privacy_ceiling="local_only")
            second = route_agent(db, registry, objective="Debug this Python code", privacy_ceiling="local_only")
        assert first.definition.agent_id == second.definition.agent_id == "orbit.developer"
        assert first.task_type == "coding"
        assert first.fingerprint == second.fingerprint
        assert "specialization" in first.explanation
        assert first.permissions.allowed_tool_categories == frozenset({"developer", "files", "utility"})
    finally:
        engine.dispose()


def test_ambiguous_task_uses_verified_general_fallback(tmp_path: Path) -> None:
    engine, factory = _db(tmp_path)
    try:
        with factory() as db:
            decision = route_agent(
                db, get_agent_registry(), objective="Debug this code and research the API", privacy_ceiling="local_only"
            )
        assert classify_task_type("Debug this code and research the API") == ("general", ("coding", "research"))
        assert decision.definition.agent_id == "orbit.generalist"
        assert "multiple specializations" in decision.explanation
        assert decision.permissions.privacy_ceiling == "local_only"
    finally:
        engine.dispose()


def test_disabled_specialist_falls_back_only_after_independent_checks(tmp_path: Path) -> None:
    engine, factory = _db(tmp_path)
    general = get_agent_registry().resolve("orbit.generalist")
    disabled = _agent(
        "orbit.developer", categories=frozenset({"developer"}), specialization="coding", enabled=False
    )
    registry = AgentRegistry((general, disabled))
    try:
        with factory() as db:
            decision = route_agent(db, registry, objective="Debug code", privacy_ceiling="local_only")
        assert decision.definition.agent_id == "orbit.generalist"
        assert any("orbit.developer" in reason and "disabled" in reason for reason in decision.rejection_reasons)
        with factory() as db:
            with pytest.raises(AgentRoutingError, match="does not satisfy"):
                route_agent(
                    db, registry, objective="Debug code", requested_agent_id="orbit.developer",
                    privacy_ceiling="local_only",
                )
    finally:
        engine.dispose()


def test_fallback_is_rejected_if_it_does_not_independently_meet_requirements(tmp_path: Path) -> None:
    engine, factory = _db(tmp_path)
    registry = AgentRegistry((
        _agent("orbit.generalist", categories=frozenset({"utility"})),
        _agent("orbit.developer", categories=frozenset({"developer"}), specialization="coding", enabled=False),
    ))
    try:
        with factory() as db:
            with pytest.raises(AgentRoutingError, match="No agent safely satisfies"):
                route_agent(db, registry, objective="Debug code", privacy_ceiling="local_only")
    finally:
        engine.dispose()


def test_capability_privacy_and_registry_integrity_fail_closed(tmp_path: Path) -> None:
    engine, factory = _db(tmp_path)
    cloud_agent = _agent(
        "orbit.cloud-research", categories=frozenset({"files"}), specialization="research", provider="cloud"
    )
    registry = AgentRegistry((cloud_agent,))
    try:
        with factory() as db:
            with pytest.raises(AgentRoutingError, match="missing required capabilities"):
                route_agent(
                    db, registry, objective="research local files", requested_agent_id=cloud_agent.agent_id,
                    required_capabilities=("tool.category.desktop",), privacy_ceiling="local_only",
                )
        with factory() as db:
            with pytest.raises(AgentRoutingError, match="unsupported"):
                route_agent(db, registry, objective="research local files", privacy_ceiling="unknown")  # type: ignore[arg-type]
        with factory() as db:
            decision = route_agent(
                db, registry, objective="research local files", requested_agent_id=cloud_agent.agent_id,
                privacy_ceiling="local_only",
            )
        assert decision.permissions.privacy_ceiling == "local_only"
        assert decision.permissions.provider_preference == "auto"

        with factory() as db:
            db.add(AgentDefinitionVersion(
                agent_id=cloud_agent.agent_id,
                version=cloud_agent.version,
                fingerprint=definition_fingerprint(cloud_agent),
                definition_json="test-pinned-definition",
            ))
            db.commit()
            changed_same_version = replace(cloud_agent, task_specializations=frozenset({"coding"}))
            with pytest.raises(AgentRoutingError, match="immutable pinned fingerprint"):
                route_agent(
                    db, AgentRegistry((changed_same_version,)), objective="research local files",
                    requested_agent_id=cloud_agent.agent_id,
                    privacy_ceiling="local_only",
                )
    finally:
        engine.dispose()


def test_invalid_specialization_and_unknown_requested_capability_are_rejected() -> None:
    with pytest.raises(ValueError, match="unknown"):
        _agent("orbit.invalid", categories=frozenset({"utility"}), specialization="shell")
    with pytest.raises(AgentRoutingError, match="invalid or contains an unknown"):
        # Routing validates the request before consulting a database or registry.
        route_agent(
            SimpleNamespace(), get_agent_registry(), objective="ordinary request",
            required_capabilities=("tool.category.shell",), privacy_ceiling="local_only",
        )


def test_orchestrator_persists_route_and_enforces_local_privacy_at_provider_boundary(tmp_path: Path) -> None:
    engine, factory = _db(tmp_path)

    class Router:
        def __init__(self) -> None:
            self.options = None

        async def generate_with_offline_fallback(self, _messages, **options):
            self.options = options
            return SimpleNamespace(result=SimpleNamespace(text="[]"))

    router = Router()
    try:
        with factory() as db:
            task = asyncio.run(AgentOrchestrator(db, router).plan(
                "Debug this Python code", owner_id="routing-owner", agent_id=None,
                task_type="auto", privacy_ceiling="local_only",
            ))
            assert task.agent_id == "orbit.developer"
            assert task.routing_task_type == "coding"
            assert task.routing_explanation
            assert task.definition_fingerprint
            assert task.privacy_ceiling == "local_only"
            assert router.options["privacy_ceiling"] == "local_only"
            assert router.options["preference"] == "local"
    finally:
        engine.dispose()
