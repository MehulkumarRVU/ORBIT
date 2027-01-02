from __future__ import annotations

import json
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from pathlib import Path
from uuid import uuid4

import pytest
from sqlalchemy import select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import sessionmaker

from app.agents.recovery import AgentRecoveryError, assess_failure, decide_recovery
from app.agents.registry import AgentRegistry, definition_fingerprint, get_agent_registry
from app.core.database import create_db_engine, init_db
from app.models.entities import (
    AgentExecution,
    AgentExecutionCheckpoint,
    AgentFailureRecovery,
    AgentFailureRecoveryEvent,
    AgentTask,
    BackgroundJob,
)
from app.security.emergency_stop import trigger_emergency_stop


def _database(tmp_path: Path):
    tmp_path.mkdir(parents=True, exist_ok=True)
    engine = create_db_engine(f"sqlite:///{tmp_path / 'recovery.db'}")
    init_db(target_engine=engine)
    factory = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)
    return engine, factory


def _failed_task(
    db,
    *,
    owner_id: str = "recovery-owner",
    classification: str = "agent_task_failed",
    job_state: str = "failed",
    retry_safe: bool = False,
    attempt_count: int = 1,
    max_attempts: int = 3,
    checkpoint_phase: str | None = None,
    registry=None,
):
    active_registry = registry or get_agent_registry()
    definition = active_registry.resolve("orbit.developer")
    task_id, job_id, execution_id = str(uuid4()), str(uuid4()), str(uuid4())
    task = AgentTask(
        id=task_id,
        owner_id=owner_id,
        agent_id=definition.agent_id,
        registry_version=definition.version,
        definition_fingerprint=definition_fingerprint(definition),
        privacy_ceiling="local_only",
        routing_task_type="coding",
        objective="Debug the local TypeScript module.",
        status="running" if job_state == "retry_wait" else (
            "cancelled" if job_state == "cancelled" else "failed"
        ),
        steps_json="[]",
        last_execution_id=execution_id,
    )
    job = BackgroundJob(
        id=job_id,
        owner_id=owner_id,
        job_type="agent_task_execution",
        resource_key=task_id,
        input_json="{}",
        state=job_state,
        attempt_count=attempt_count,
        max_attempts=max_attempts,
        retry_safe=retry_safe,
        error_classification=classification,
        error_summary="sensitive diagnostic: API key=never-store-this",
        idempotency_key=f"recovery-{job_id[:12]}",
    )
    execution = AgentExecution(
        id=execution_id,
        owner_id=owner_id,
        agent_id=definition.agent_id,
        registry_version=definition.version,
        definition_fingerprint=definition_fingerprint(definition),
        privacy_ceiling="local_only",
        task_id=task_id,
        job_id=job_id,
        status="running" if job_state == "retry_wait" else (
            "cancelled" if job_state == "cancelled" else "failed"
        ),
        checkpoint_version=1 if checkpoint_phase else 0,
        ownership_generation=1,
    )
    db.add_all((task, job, execution))
    db.flush()
    if checkpoint_phase:
        db.add(AgentExecutionCheckpoint(
            id=str(uuid4()),
            owner_id=owner_id,
            job_id=job_id,
            task_id=task_id,
            execution_id=execution_id,
            version=1,
            ownership_generation=1,
            reservation_generation=1,
            phase=checkpoint_phase,
            next_step_index=0,
            task_steps_sha256="a" * 64,
        ))
    db.commit()
    return task, job


@pytest.mark.parametrize(
    ("classification", "job_state", "checkpoint_phase", "expected"),
    [
        ("agent_task_failed", "failed", None, "recoverable_application_failure"),
        ("API key=never-store-this", "failed", None, "recoverable_application_failure"),
        ("provider_unavailable", "failed", None, "agent_provider_unavailability"),
        ("authorization_denied", "failed", None, "permission_policy_rejection"),
        ("dependency_failed", "cancelled", None, "dependency_failure"),
        ("execution_timeout", "failed", None, "expired_execution_or_claim"),
        ("cancelled", "cancelled", None, "cancellation"),
        ("agent_task_failed", "failed", "dispatching", "uncertain_external_side_effect"),
    ],
)
def test_failure_classification_persists_safe_provenance(
    tmp_path: Path,
    classification: str,
    job_state: str,
    checkpoint_phase: str | None,
    expected: str,
) -> None:
    engine, factory = _database(tmp_path)
    try:
        with factory() as db:
            task, _job = _failed_task(
                db,
                classification=classification,
                job_state=job_state,
                checkpoint_phase=checkpoint_phase,
            )
            result = assess_failure(
                db, task_id=task.id, owner_id=task.owner_id, registry=get_agent_registry()
            )
            assert result.classification == expected
            assert result.status == "proposed"
            assert len(result.failure_fingerprint) == 64
            assert "sensitive diagnostic" not in result.evidence_json
            assert "never-store-this" not in result.evidence_json
            event = db.scalar(select(AgentFailureRecoveryEvent).where(
                AgentFailureRecoveryEvent.recovery_id == result.id,
            ))
            assert event is not None
            assert "never-store-this" not in event.detail_json
    finally:
        engine.dispose()


def test_recovery_assessment_is_idempotent_owner_scoped_and_untrusted_output_is_omitted(
    tmp_path: Path,
) -> None:
    engine, factory = _database(tmp_path)
    try:
        with factory() as db:
            task, _job = _failed_task(db, classification="provider_unavailable")
            first = assess_failure(
                db, task_id=task.id, owner_id=task.owner_id, registry=get_agent_registry()
            )
            duplicate = assess_failure(
                db, task_id=task.id, owner_id=task.owner_id, registry=get_agent_registry()
            )
            assert duplicate.id == first.id
            assert len(first.replacement_agents_json) > 2
            assert first.recommended_action == "human_intervention"
            with pytest.raises(LookupError):
                assess_failure(
                    db, task_id=task.id, owner_id="different-owner", registry=get_agent_registry()
                )
            serialized = json.dumps({
                "evidence": json.loads(first.evidence_json),
                "history": [event.detail_json for event in db.scalars(select(AgentFailureRecoveryEvent)).all()],
            })
            assert "never-store-this" not in serialized
            assert "API key" not in serialized
    finally:
        engine.dispose()


def test_concurrent_assessment_is_idempotent_and_recovery_history_is_append_only(
    tmp_path: Path,
) -> None:
    engine, factory = _database(tmp_path)
    try:
        with factory() as db:
            task, _job = _failed_task(db)
            task_id, owner_id = task.id, task.owner_id

        def assess_once() -> str:
            with factory() as db:
                return assess_failure(
                    db,
                    task_id=task_id,
                    owner_id=owner_id,
                    registry=get_agent_registry(),
                ).id

        with ThreadPoolExecutor(max_workers=2) as pool:
            recovery_ids = list(pool.map(lambda _index: assess_once(), range(2)))
        assert recovery_ids[0] == recovery_ids[1]

        with factory() as db:
            recovery = db.get(AgentFailureRecovery, recovery_ids[0])
            assert recovery is not None
            event = db.scalar(select(AgentFailureRecoveryEvent).where(
                AgentFailureRecoveryEvent.recovery_id == recovery.id,
            ))
            assert event is not None
            with pytest.raises(IntegrityError, match="append-only"):
                db.execute(text(
                    "UPDATE agent_failure_recovery_events SET event_type = 'tampered' WHERE id = :id"
                ), {"id": event.id})
            db.rollback()
            with pytest.raises(IntegrityError, match="append-only"):
                db.execute(text(
                    "DELETE FROM agent_failure_recovery_events WHERE id = :id"
                ), {"id": event.id})
            db.rollback()
    finally:
        engine.dispose()


def test_retry_recommendation_requires_existing_m2_retry_and_remaining_budget(tmp_path: Path) -> None:
    engine, factory = _database(tmp_path)
    try:
        with factory() as db:
            task, job = _failed_task(
                db,
                classification="provider_unavailable",
                job_state="retry_wait",
                retry_safe=True,
                attempt_count=1,
                max_attempts=2,
                checkpoint_phase="ready",
            )
            scheduled = assess_failure(
                db, task_id=task.id, owner_id=task.owner_id, registry=get_agent_registry()
            )
            options = json.loads(scheduled.options_json)
            retry = next(item for item in options if item["action"] == "retry")
            assert retry["available"] is True
            assert scheduled.recommended_action == "retry"

            job.attempt_count = job.max_attempts
            db.commit()
            exhausted = assess_failure(
                db, task_id=task.id, owner_id=task.owner_id, registry=get_agent_registry()
            )
            exhausted_retry = next(item for item in json.loads(exhausted.options_json) if item["action"] == "retry")
            assert exhausted_retry["available"] is False
            assert exhausted.recommended_action != "retry"
    finally:
        engine.dispose()


def test_uncertain_dispatch_never_offers_retry_even_when_job_flag_is_set(tmp_path: Path) -> None:
    engine, factory = _database(tmp_path)
    try:
        with factory() as db:
            task, _job = _failed_task(
                db,
                classification="provider_unavailable",
                job_state="retry_wait",
                retry_safe=True,
                checkpoint_phase="dispatching",
            )
            result = assess_failure(
                db, task_id=task.id, owner_id=task.owner_id, registry=get_agent_registry()
            )
            retry = next(item for item in json.loads(result.options_json) if item["action"] == "retry")
            assert result.classification == "uncertain_external_side_effect"
            assert retry["available"] is False
            assert result.recommended_action == "human_intervention"
    finally:
        engine.dispose()


def test_replacement_routing_stays_within_source_permissions_and_registry_pins(tmp_path: Path) -> None:
    engine, factory = _database(tmp_path)
    try:
        with factory() as db:
            task, _job = _failed_task(db, classification="provider_unavailable")
            result = assess_failure(
                db, task_id=task.id, owner_id=task.owner_id, registry=get_agent_registry()
            )
            alternatives = json.loads(result.replacement_agents_json)
            assert alternatives
            assert all(item["agent_id"] != task.agent_id for item in alternatives)
            assert all(
                set(item["effective_capabilities"]) <= {
                    "task.plan", "tool.category.developer", "tool.category.files", "tool.category.utility",
                }
                for item in alternatives
            )
            stale_registry = AgentRegistry(tuple(
                replace(item, version=item.version + 1)
                if item.agent_id == task.agent_id else item
                for item in get_agent_registry().list_current()
            ))
            with pytest.raises(AgentRecoveryError, match="Failure evidence changed"):
                decide_recovery(
                    db,
                    recovery_id=result.id,
                    owner_id=task.owner_id,
                    decision="approve",
                    action="replacement_agent",
                    registry=stale_registry,
                )
    finally:
        engine.dispose()


def test_privacy_change_blocks_an_existing_recovery_assessment(tmp_path: Path) -> None:
    engine, factory = _database(tmp_path)
    try:
        with factory() as db:
            task, _job = _failed_task(db)
            result = assess_failure(
                db, task_id=task.id, owner_id=task.owner_id, registry=get_agent_registry()
            )
            task.privacy_ceiling = "cloud_allowed"
            db.commit()
            with pytest.raises(AgentRecoveryError, match="Failure evidence changed"):
                decide_recovery(
                    db,
                    recovery_id=result.id,
                    owner_id=task.owner_id,
                    decision="reject",
                    action="human_intervention",
                    registry=get_agent_registry(),
                )
            db.refresh(result)
            assert result.status == "blocked"
    finally:
        engine.dispose()


def test_permission_definition_change_blocks_an_existing_recovery_assessment(
    tmp_path: Path,
) -> None:
    engine, factory = _database(tmp_path)
    try:
        with factory() as db:
            task, _job = _failed_task(db, classification="provider_unavailable")
            result = assess_failure(
                db, task_id=task.id, owner_id=task.owner_id, registry=get_agent_registry()
            )
            narrowed_registry = AgentRegistry(tuple(
                replace(
                    item,
                    capabilities=frozenset({"task.plan", "tool.category.utility"}),
                    allowed_tool_categories=frozenset({"utility"}),
                )
                if item.agent_id == task.agent_id else item
                for item in get_agent_registry().list_current()
            ))
            with pytest.raises(AgentRecoveryError, match="Failure evidence changed"):
                decide_recovery(
                    db,
                    recovery_id=result.id,
                    owner_id=task.owner_id,
                    decision="approve",
                    action="replacement_agent",
                    registry=narrowed_registry,
                )
            db.refresh(result)
            assert result.status == "blocked"
    finally:
        engine.dispose()


def test_failure_analysis_does_not_read_memory_or_shared_grants(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    from app.memory.service import MemoryService

    def forbidden_retrieval(*_args, **_kwargs):
        raise AssertionError("Recovery classification must not retrieve memory.")

    monkeypatch.setattr(MemoryService, "retrieve_agent_context", forbidden_retrieval)
    engine, factory = _database(tmp_path)
    try:
        with factory() as db:
            task, _job = _failed_task(db, classification="dependency_failed")
            assessment = assess_failure(
                db, task_id=task.id, owner_id=task.owner_id, registry=get_agent_registry()
            )
            assert assessment.classification == "dependency_failure"
    finally:
        engine.dispose()


def test_emergency_stop_blocks_assessment_and_recovery_decisions(tmp_path: Path) -> None:
    engine, factory = _database(tmp_path)
    try:
        with factory() as db:
            task, _job = _failed_task(db)
            trigger_emergency_stop(db, "stop recovery", "recovery test")
            with pytest.raises(AgentRecoveryError, match="SecurityAuthority"):
                assess_failure(
                    db, task_id=task.id, owner_id=task.owner_id, registry=get_agent_registry()
                )
            assert db.scalar(select(AgentFailureRecovery.id)) is None
    finally:
        engine.dispose()


def test_recovery_approval_is_required_and_expiry_is_persisted(tmp_path: Path) -> None:
    engine, factory = _database(tmp_path)
    try:
        with factory() as db:
            task, _job = _failed_task(db)
            result = assess_failure(
                db, task_id=task.id, owner_id=task.owner_id, registry=get_agent_registry()
            )
            with pytest.raises(AgentRecoveryError, match="unavailable"):
                decide_recovery(
                    db,
                    recovery_id=result.id,
                    owner_id=task.owner_id,
                    decision="approve",
                    action="replan",
                    registry=get_agent_registry(),
                )
            result.expires_at = result.created_at
            db.commit()
            with pytest.raises(AgentRecoveryError, match="expired"):
                decide_recovery(
                    db,
                    recovery_id=result.id,
                    owner_id=task.owner_id,
                    decision="reject",
                    action="human_intervention",
                    registry=get_agent_registry(),
                )
            db.refresh(result)
            assert result.status == "expired"
            assert db.scalar(select(AgentFailureRecoveryEvent.event_type).where(
                AgentFailureRecoveryEvent.recovery_id == result.id,
                AgentFailureRecoveryEvent.event_type == "expired",
            )) == "expired"
    finally:
        engine.dispose()
