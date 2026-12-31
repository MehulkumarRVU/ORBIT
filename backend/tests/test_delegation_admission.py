from __future__ import annotations

import json
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import timedelta
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import pytest
from sqlalchemy import func, select, text
from sqlalchemy.orm import sessionmaker

from app.agents.checkpoints import ExecutionCursor, _steps_digest, start_or_resume_background_execution
from app.agents.orchestrator import AgentOrchestrator
from app.agents.delegation import ChildAdmission, DelegationAdmissionError, admit_children
from app.agents.registry import (
    AgentDefinition,
    AgentExecutionContext,
    AgentRegistry,
    definition_fingerprint,
    pin_definition_version,
)
from app.agents.task_reservation import AgentTaskReservation, reserve_agent_task
from app.core.database import create_db_engine, init_db
from app.jobs.fencing import JobLeaseFence
from app.jobs.service import JobConflictError, JobService, transition_job, utcnow
from app.jobs.worker import JobWorker
from app.models.entities import (
    AgentDelegation,
    AgentDelegationRequest,
    AgentExecution,
    AgentExecutionCheckpoint,
    AgentTask,
    BackgroundJob,
    BackgroundJobEvent,
    DailyPolicyLimit,
    SystemControlState,
)
from app.security.emergency_stop import trigger_emergency_stop
from app.tools.execution_fence import ExecutionFenceLost


@pytest.fixture()
def delegation_db(tmp_path: Path):
    engine = create_db_engine(f"sqlite:///{tmp_path / 'delegation.db'}")
    init_db(engine)
    factory = sessionmaker(bind=engine, autoflush=False, autocommit=False, expire_on_commit=False)
    try:
        yield factory
    finally:
        engine.dispose()


def _definition(
    agent_id: str, *, parent: bool = False, provider: str = "local",
    allowed_children: tuple[str, ...] | None = None,
) -> AgentDefinition:
    return AgentDefinition(
        agent_id=agent_id,
        display_name=agent_id,
        description="Controlled test definition for child admission.",
        role="test",
        capabilities=frozenset({"task.plan", "tool.category.utility"}),
        allowed_tool_categories=frozenset({"utility"}),
        provider_preference=provider,  # type: ignore[arg-type]
        version=1,
        delegation_policy_version=1 if parent else 0,
        allowed_child_agent_ids=allowed_children if parent and allowed_children is not None else ("orbit.child",) if parent else (),
    )


def _running_parent(delegation_db, *, nested_child: bool = False, sibling: bool = False):
    parent_def = _definition(
        "orbit.parent", parent=True,
        allowed_children=("orbit.child", "orbit.sibling") if sibling else ("orbit.child",),
    )
    child_def = _definition("orbit.child", provider="local") if nested_child else _definition("orbit.child", provider="cloud")
    grandchild_def = _definition("orbit.grandchild") if nested_child else None
    sibling_def = _definition("orbit.sibling", provider="local") if sibling else None
    if nested_child:
        child_def = replace(_definition("orbit.child", parent=True), allowed_child_agent_ids=("orbit.grandchild",))
    definitions = tuple(
        item for item in (parent_def, child_def, grandchild_def, sibling_def) if item is not None
    )
    registry = AgentRegistry(definitions)
    with delegation_db() as db:
        parent_fingerprint = pin_definition_version(db, parent_def)
        child_fingerprint = pin_definition_version(db, child_def)
        if grandchild_def is not None:
            pin_definition_version(db, grandchild_def)
        if sibling_def is not None:
            pin_definition_version(db, sibling_def)
        task = AgentTask(
            owner_id="owner", agent_id=parent_def.agent_id, registry_version=1,
            definition_fingerprint=parent_fingerprint, privacy_ceiling="local_only",
            objective="Parent objective", status="planned", steps_json=json.dumps([{"id": 0, "action": "delegate"}]),
        )
        db.add(task)
        if db.get(SystemControlState, "global") is None:
            db.add(SystemControlState(id="global", mode="active", reason="", triggered_by=""))
        if db.scalar(select(DailyPolicyLimit).where(DailyPolicyLimit.action_type == "agent_delegate")) is None:
            db.add(DailyPolicyLimit(
                action_type="agent_delegate", max_per_day=5, used_today=0,
                quota_date=utcnow().date().isoformat(), enabled=True,
            ))
        db.commit()
        db.refresh(task)
        task_id = task.id
        db.add(BackgroundJob(
            owner_id="owner", job_type="agent_task_execution", resource_key=task_id,
            input_json=json.dumps({"task_id": task_id, "approval_ids": []}), state="running",
            scheduled_at=utcnow(), attempt_count=1, max_attempts=3, retry_safe=False,
            idempotency_key=f"parent-job-{task.id}", worker_token="worker-token", ownership_generation=1,
            lease_expires_at=utcnow() + timedelta(seconds=120),
        ))
        db.commit()
        job = db.scalar(select(BackgroundJob).where(BackgroundJob.resource_key == task_id))
        assert job is not None
        job_id = job.id
        job_expires_at = job.lease_expires_at
        task.status = "planned"
        db.commit()
        reservation = reserve_agent_task(db, task_id, "owner", lease_seconds=120, lease_expires_at=job_expires_at)
        assert reservation is not None

    fence = JobLeaseFence(
        delegation_db, job_id=job_id, owner_id="owner", worker_token="worker-token", generation=1, lease_seconds=120
    )
    fence.bind_task_reservation(reservation)
    cursor = start_or_resume_background_execution(
        delegation_db,
        task_id=task_id,
        owner_id="owner",
        reservation=reservation,
        fence=fence,
        agent_id=parent_def.agent_id,
        registry_version=parent_def.version,
        definition_fingerprint=parent_fingerprint,
        privacy_ceiling="local_only",
    )
    context = AgentExecutionContext(
        owner_id="owner", agent_id=parent_def.agent_id, registry_version=1,
        definition_fingerprint=parent_fingerprint, parent_execution_id=None,
        task_id=task_id, execution_id=cursor.execution_id,
        allowed_tool_categories=frozenset({"utility"}), provider_preference="local",
        preferred_model=None, privacy_ceiling="local_only", context_access="none",
    )
    return registry, parent_def, child_def, context, reservation, fence, cursor, task_id, job_id, child_fingerprint


def test_admission_is_atomic_idempotent_and_not_dispatchable(delegation_db) -> None:
    registry, _, _, context, reservation, fence, cursor, task_id, job_id, _ = _running_parent(delegation_db)
    request = (ChildAdmission("orbit.child", 1, "Summarize public project notes."),)
    result = admit_children(
        delegation_db, parent_context=context, parent_reservation=reservation, parent_fence=fence,
        parent_step_id=0, expected_checkpoint_version=cursor.version, request_key="delegate-request-001",
        children=request, registry=registry,
    )
    assert len(result.children) == 1
    with delegation_db() as db:
        parent_job = db.get(BackgroundJob, job_id)
        parent_task = db.get(AgentTask, task_id)
        parent_execution = db.get(AgentExecution, context.execution_id)
        assert parent_job is not None and parent_job.state == "waiting_children"
        assert parent_task is not None and parent_task.status == "waiting_children"
        assert parent_task.execution_token is None
        assert parent_execution is not None and parent_execution.status == "waiting_children"
        child_job = db.get(BackgroundJob, result.children[0].job_id)
        assert child_job is not None and child_job.state == "queued"
        assert child_job.job_type == "delegated_agent_task_execution"
        assert db.scalar(select(DailyPolicyLimit.used_today).where(DailyPolicyLimit.action_type == "agent_delegate")) == 1
        checkpoint = db.scalar(select(AgentExecutionCheckpoint).where(
            AgentExecutionCheckpoint.execution_id == context.execution_id,
            AgentExecutionCheckpoint.version == cursor.version + 1,
        ))
        assert checkpoint is not None and checkpoint.phase == "waiting_child"

    replay = admit_children(
        delegation_db, parent_context=context, parent_reservation=reservation, parent_fence=fence,
        parent_step_id=0, expected_checkpoint_version=cursor.version, request_key="delegate-request-001",
        children=request, registry=registry,
    )
    assert replay.replayed is True
    assert replay.children == result.children
    with delegation_db() as db:
        assert db.scalar(select(DailyPolicyLimit.used_today).where(DailyPolicyLimit.action_type == "agent_delegate")) == 1
        assert db.scalar(select(func.count()).select_from(AgentDelegationRequest)) == 1
        assert db.scalar(select(func.count()).select_from(AgentDelegation)) == 1
    worker = JobWorker(delegation_db)
    assert worker._claim_one() is None


def test_admission_rejects_changed_idempotency_content_without_partial_rows(delegation_db) -> None:
    registry, _, _, context, reservation, fence, cursor, _, _, _ = _running_parent(delegation_db)
    kwargs = dict(
        session_factory=delegation_db, parent_context=context, parent_reservation=reservation,
        parent_fence=fence, parent_step_id=0, expected_checkpoint_version=cursor.version,
        request_key="delegate-request-002", registry=registry,
    )
    admit_children(**kwargs, children=(ChildAdmission("orbit.child", 1, "First objective."),))
    with pytest.raises(DelegationAdmissionError, match="different content"):
        admit_children(**kwargs, children=(ChildAdmission("orbit.child", 1, "Changed objective."),))
    with delegation_db() as db:
        assert db.scalar(select(func.count()).select_from(AgentDelegationRequest)) == 1
        assert db.scalar(select(func.count()).select_from(AgentDelegation)) == 1
        assert db.scalar(select(DailyPolicyLimit.used_today).where(DailyPolicyLimit.action_type == "agent_delegate")) == 1


def test_admission_fails_closed_for_missing_quota_and_unapproved_child(delegation_db) -> None:
    registry, parent_def, child_def, context, reservation, fence, cursor, _, _, _ = _running_parent(delegation_db)
    with delegation_db() as db:
        db.query(DailyPolicyLimit).delete()
        db.commit()
    with pytest.raises(DelegationAdmissionError, match="daily delegation policy"):
        admit_children(
            delegation_db, parent_context=context, parent_reservation=reservation, parent_fence=fence,
            parent_step_id=0, expected_checkpoint_version=cursor.version, request_key="delegate-request-003",
            children=(ChildAdmission(child_def.agent_id, 1, "Bounded objective."),), registry=registry,
        )
    nondelegating = AgentDefinition(
        agent_id="orbit.other", display_name="other", description="No delegation allowlist.", role="test",
        capabilities=parent_def.capabilities, allowed_tool_categories=parent_def.allowed_tool_categories,
        provider_preference="local", version=1,
    )
    denied_registry = AgentRegistry((parent_def, child_def, nondelegating))
    with delegation_db() as db:
        pin_definition_version(db, nondelegating)
        db.add(DailyPolicyLimit(
            action_type="agent_delegate", max_per_day=5, used_today=0,
            quota_date=utcnow().date().isoformat(), enabled=True,
        ))
        db.commit()
    with pytest.raises(DelegationAdmissionError, match="does not allow"):
        admit_children(
            delegation_db, parent_context=context, parent_reservation=reservation, parent_fence=fence,
            parent_step_id=0, expected_checkpoint_version=cursor.version, request_key="delegate-request-004",
            children=(ChildAdmission("orbit.other", 1, "Bounded objective."),), registry=denied_registry,
        )
    with delegation_db() as db:
        assert db.scalar(select(func.count()).select_from(AgentDelegationRequest)) == 0
        assert db.scalar(select(func.count()).select_from(AgentDelegation)) == 0


def test_child_definition_must_be_immutable_pinned_version(delegation_db) -> None:
    registry, _, child, context, reservation, fence, cursor, _, _, _ = _running_parent(delegation_db)
    changed = AgentDefinition(
        agent_id=child.agent_id, display_name="Changed child", description=child.description, role=child.role,
        capabilities=child.capabilities, allowed_tool_categories=child.allowed_tool_categories,
        provider_preference=child.provider_preference, version=child.version,
    )
    changed_registry = AgentRegistry((registry.resolve("orbit.parent", 1), changed))
    with pytest.raises(DelegationAdmissionError, match="fingerprint changed"):
        admit_children(
            delegation_db, parent_context=context, parent_reservation=reservation, parent_fence=fence,
            parent_step_id=0, expected_checkpoint_version=cursor.version, request_key="delegate-request-005",
            children=(ChildAdmission(child.agent_id, 1, "Bounded objective."),), registry=changed_registry,
        )


def test_concurrent_identical_admission_has_one_batch_and_one_charge(delegation_db) -> None:
    registry, _, _, context, reservation, fence, cursor, _, _, _ = _running_parent(delegation_db)
    child_batch = (ChildAdmission("orbit.child", 1, "Concurrent stable request."),)

    def submit():
        return admit_children(
            delegation_db, parent_context=context, parent_reservation=reservation, parent_fence=fence,
            parent_step_id=0, expected_checkpoint_version=cursor.version, request_key="delegate-race-0001",
            children=child_batch, registry=registry,
        )

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(lambda _: submit(), range(2)))
    assert results[0].request_id == results[1].request_id
    assert results[0].children == results[1].children
    assert sum(result.replayed for result in results) == 1
    with delegation_db() as db:
        assert db.scalar(select(func.count()).select_from(AgentDelegationRequest)) == 1
        assert db.scalar(select(func.count()).select_from(AgentDelegation)) == 1
        assert db.scalar(select(DailyPolicyLimit.used_today).where(DailyPolicyLimit.action_type == "agent_delegate")) == 1


def test_emergency_stop_denies_admission_without_partial_child_rows(delegation_db) -> None:
    registry, _, _, context, reservation, fence, cursor, _, _, _ = _running_parent(delegation_db)
    with delegation_db() as db:
        trigger_emergency_stop(db, "test stop", "owner")
    with pytest.raises(DelegationAdmissionError, match="Emergency Stop"):
        admit_children(
            delegation_db, parent_context=context, parent_reservation=reservation, parent_fence=fence,
            parent_step_id=0, expected_checkpoint_version=cursor.version, request_key="delegate-stop-0001",
            children=(ChildAdmission("orbit.child", 1, "Must not be admitted."),), registry=registry,
        )
    with delegation_db() as db:
        assert db.scalar(select(func.count()).select_from(AgentDelegationRequest)) == 0
        assert db.scalar(select(func.count()).select_from(AgentDelegation)) == 0


def test_delegation_schema_migration_is_idempotent(delegation_db) -> None:
    engine = delegation_db.kw["bind"]
    init_db(engine)
    init_db(engine)
    with engine.connect() as connection:
        tables = {
            row[0]
            for row in connection.exec_driver_sql(
                "SELECT name FROM sqlite_master WHERE type='table'"
            ).all()
        }
        execution_columns = {
            row[1] for row in connection.exec_driver_sql("PRAGMA table_info(agent_executions)").all()
        }
        checkpoint_columns = {
            row[1] for row in connection.exec_driver_sql("PRAGMA table_info(agent_execution_checkpoints)").all()
        }
        trigger_names = {
            row[0]
            for row in connection.exec_driver_sql(
                "SELECT name FROM sqlite_master WHERE type='trigger'"
            ).all()
        }
    assert {"agent_delegation_requests", "agent_delegations"} <= tables
    assert {"root_execution_id", "delegation_depth"} <= execution_columns
    assert "delegation_request_id" in checkpoint_columns
    assert "agent_delegation_requests_no_update" in trigger_names
    assert "agent_delegation_requests_no_delete" in trigger_names


def test_uncertain_local_parent_fence_blocks_new_admission(delegation_db) -> None:
    registry, _, _, context, reservation, fence, cursor, _, _, _ = _running_parent(delegation_db)
    fence.mark_lost("database_error")
    with pytest.raises(ExecutionFenceLost, match="ownership is already uncertain"):
        admit_children(
            delegation_db, parent_context=context, parent_reservation=reservation, parent_fence=fence,
            parent_step_id=0, expected_checkpoint_version=cursor.version, request_key="delegate-lost-0001",
            children=(ChildAdmission("orbit.child", 1, "Should not be admitted."),), registry=registry,
        )
    with delegation_db() as db:
        assert db.scalar(select(func.count()).select_from(AgentDelegationRequest)) == 0
        assert db.scalar(select(func.count()).select_from(AgentDelegation)) == 0


def test_parent_cancellation_terminalizes_admitted_child(delegation_db) -> None:
    registry, _, _, context, reservation, fence, cursor, _, parent_job_id, _ = _running_parent(delegation_db)
    admitted = admit_children(
        delegation_db, parent_context=context, parent_reservation=reservation, parent_fence=fence,
        parent_step_id=0, expected_checkpoint_version=cursor.version, request_key="delegate-cancel-0001",
        children=(ChildAdmission("orbit.child", 1, "Cancel with parent."),), registry=registry,
    )
    with delegation_db() as db:
        cancelled = JobService(db).cancel(parent_job_id, "owner")
        assert cancelled.state == "cancelled"
    with delegation_db() as db:
        child_job = db.get(BackgroundJob, admitted.children[0].job_id)
        child_task = db.get(AgentTask, admitted.children[0].task_id)
        child_execution = db.get(AgentExecution, admitted.children[0].execution_id)
        edge = db.get(AgentDelegation, admitted.children[0].delegation_id)
        assert child_job is not None and child_job.state == "cancelled"
        assert child_task is not None and child_task.status == "cancelled"
        assert child_execution is not None and child_execution.status == "cancelled"
        assert edge is not None and edge.status == "cancelled"


def test_parent_task_identity_drift_fails_closed(delegation_db) -> None:
    registry, _, _, context, reservation, fence, cursor, task_id, _, _ = _running_parent(delegation_db)
    with delegation_db() as db:
        task = db.get(AgentTask, task_id)
        assert task is not None
        task.definition_fingerprint = "0" * 64
        db.commit()
    with pytest.raises(DelegationAdmissionError, match="task and logical execution identity"):
        admit_children(
            delegation_db, parent_context=context, parent_reservation=reservation, parent_fence=fence,
            parent_step_id=0, expected_checkpoint_version=cursor.version, request_key="delegate-drift-0001",
            children=(ChildAdmission("orbit.child", 1, "Do not admit."),), registry=registry,
        )
    with delegation_db() as db:
        assert db.scalar(select(func.count()).select_from(AgentDelegationRequest)) == 0


def _admit_one_child(delegation_db, *, request_key: str):
    registry, _, _, context, reservation, fence, cursor, *_ = _running_parent(delegation_db)
    result = admit_children(
        delegation_db, parent_context=context, parent_reservation=reservation, parent_fence=fence,
        parent_step_id=0, expected_checkpoint_version=cursor.version, request_key=request_key,
        children=(ChildAdmission("orbit.child", 1, "Admitted but intentionally not executable."),),
        registry=registry,
    )
    return result


def _make_child_running_with_checkpoint(delegation_db, child, *, phase: str = "attempt_started"):
    """Build the persisted shape emitted by the durable execution checkpoint path."""
    child_steps = json.dumps([{"id": 0, "action": "test", "tool": "utility.test", "arguments": {}}])
    lease_until = utcnow() + timedelta(seconds=120)
    with delegation_db() as db:
        task = db.get(AgentTask, child.task_id)
        execution = db.get(AgentExecution, child.execution_id)
        job = db.get(BackgroundJob, child.job_id)
        assert task is not None and execution is not None and job is not None
        task.status = "running"
        task.steps_json = child_steps
        task.execution_owner_id = "owner"
        task.execution_token = "child-reservation-token"
        task.execution_generation = 1
        task.execution_lease_expires_at = lease_until
        execution.status = "running"
        execution.ownership_generation = 1
        execution.checkpoint_version = 1
        execution.started_at = utcnow()
        job.state = "running"
        job.worker_token = "child-worker-token"
        job.ownership_generation = 1
        job.lease_expires_at = lease_until
        job.attempt_count = 1
        job.started_at = utcnow()
        active_step_id = 0 if phase == "dispatching" else None
        db.add(AgentExecutionCheckpoint(
            owner_id="owner", job_id=job.id, task_id=task.id, execution_id=execution.id,
            version=1, ownership_generation=1, reservation_generation=1,
            phase=phase, next_step_index=0, active_step_id=active_step_id,
            task_steps_sha256=_steps_digest(child_steps),
        ))
        db.commit()
    return child_steps


def _drop_checkpoint_guards(delegation_db, *, drop_version_index: bool = False) -> None:
    engine = delegation_db.kw["bind"]
    with engine.begin() as connection:
        connection.exec_driver_sql("DROP TRIGGER IF EXISTS agent_execution_checkpoints_no_update")
        connection.exec_driver_sql("DROP TRIGGER IF EXISTS agent_execution_checkpoints_no_delete")
        if drop_version_index:
            connection.exec_driver_sql("DROP INDEX uq_agent_execution_checkpoint_version")


def _protected_state_snapshot(factory) -> tuple:
    models = (
        AgentTask, AgentExecution, AgentDelegationRequest, AgentDelegation,
        AgentExecutionCheckpoint, BackgroundJob, BackgroundJobEvent, DailyPolicyLimit,
    )
    with factory() as db:
        snapshot = []
        for model in models:
            rows = db.scalars(select(model)).all()
            values = [tuple(getattr(row, column.key) for column in model.__table__.columns) for row in rows]
            snapshot.append((model.__tablename__, tuple(sorted(values, key=repr))))
        return tuple(snapshot)


def _running_nested_parent(delegation_db):
    registry, _, child_definition, root_context, root_reservation, root_fence, root_cursor, *_ = _running_parent(
        delegation_db, nested_child=True,
    )
    first = admit_children(
        delegation_db, parent_context=root_context, parent_reservation=root_reservation,
        parent_fence=root_fence, parent_step_id=0, expected_checkpoint_version=root_cursor.version,
        request_key="nested-root-admission-01",
        children=(ChildAdmission("orbit.child", 1, "Create a durable nested parent."),), registry=registry,
    )
    child = first.children[0]
    task_token = "nested-task-reservation-token"
    worker_token = "nested-worker-token"
    lease_until = utcnow() + timedelta(seconds=120)
    child_steps = json.dumps([{"id": 0, "action": "delegate"}])
    with delegation_db() as db:
        task = db.get(AgentTask, child.task_id)
        execution = db.get(AgentExecution, child.execution_id)
        job = db.get(BackgroundJob, child.job_id)
        assert task is not None and execution is not None and job is not None
        task.status = "running"
        task.steps_json = child_steps
        task.execution_owner_id = "owner"
        task.execution_token = task_token
        task.execution_generation = 1
        task.execution_lease_expires_at = lease_until
        execution.status = "running"
        execution.ownership_generation = 1
        execution.checkpoint_version = 1
        execution.started_at = utcnow()
        job.state = "running"
        job.worker_token = worker_token
        job.ownership_generation = 1
        job.lease_expires_at = lease_until
        job.attempt_count = 1
        job.started_at = utcnow()
        db.add(AgentExecutionCheckpoint(
            owner_id="owner", job_id=job.id, task_id=task.id, execution_id=execution.id,
            version=1, ownership_generation=1, reservation_generation=1,
            phase="attempt_started", next_step_index=0, active_step_id=None,
            task_steps_sha256=_steps_digest(child_steps),
        ))
        db.commit()

    nested_reservation = AgentTaskReservation(
        task_id=child.task_id, owner_id="owner", token=task_token, generation=1, lease_seconds=120,
    )
    nested_fence = JobLeaseFence(
        delegation_db, job_id=child.job_id, owner_id="owner", worker_token=worker_token,
        generation=1, lease_seconds=120,
    )
    nested_fence.bind_task_reservation(nested_reservation)
    nested_context = AgentExecutionContext(
        owner_id="owner", agent_id=child_definition.agent_id, registry_version=child_definition.version,
        definition_fingerprint=definition_fingerprint(child_definition),
        parent_execution_id=root_context.execution_id, task_id=child.task_id, execution_id=child.execution_id,
        allowed_tool_categories=frozenset({"utility"}), provider_preference="local", preferred_model=None,
        privacy_ceiling="local_only", context_access="none",
    )
    nested_cursor = ExecutionCursor(child.execution_id, 1, 0, "attempt_started")
    return registry, nested_context, nested_reservation, nested_fence, nested_cursor, first.children[0], root_context


def test_admitted_child_rejected_by_sync_orchestrator_service_and_reservation_without_mutation(delegation_db) -> None:
    admitted = _admit_one_child(delegation_db, request_key="delegate-sync-guard-01")
    with delegation_db() as db:
        child = db.get(AgentTask, admitted.children[0].task_id)
        assert child is not None
        task_before = (child.status, child.last_execution_id, child.execution_token, child.execution_generation)
        execution = db.get(AgentExecution, admitted.children[0].execution_id)
        assert execution is not None
        execution_before = (execution.status, execution.checkpoint_version, execution.parent_execution_id)
        edge = db.get(AgentDelegation, admitted.children[0].delegation_id)
        assert edge is not None
        edge_before = (edge.status, edge.child_execution_id, edge.child_job_id)
        job = db.get(BackgroundJob, admitted.children[0].job_id)
        assert job is not None
        job_before = (job.state, job.ownership_generation, job.worker_token)
        checkpoint_count = db.scalar(select(func.count()).select_from(AgentExecutionCheckpoint))
        quota_before = db.scalar(select(DailyPolicyLimit.used_today).where(
            DailyPolicyLimit.action_type == "agent_delegate"
        ))

        with pytest.raises(PermissionError, match="Admitted delegated child"):
            AgentOrchestrator(db, SimpleNamespace()).execute(child.id, owner_id="owner")
        assert reserve_agent_task(db, child.id, "owner") is None
        with pytest.raises(JobConflictError, match="Admitted delegated child"):
            JobService(db).create_agent_execution(
                owner_id="owner", task_id=child.id, approval_ids=[], idempotency_key="sync-child-job-01",
            )

    with delegation_db() as db:
        child = db.get(AgentTask, admitted.children[0].task_id)
        execution = db.get(AgentExecution, admitted.children[0].execution_id)
        edge = db.get(AgentDelegation, admitted.children[0].delegation_id)
        job = db.get(BackgroundJob, admitted.children[0].job_id)
        assert child is not None and (child.status, child.last_execution_id, child.execution_token, child.execution_generation) == task_before
        assert execution is not None and (execution.status, execution.checkpoint_version, execution.parent_execution_id) == execution_before
        assert edge is not None and (edge.status, edge.child_execution_id, edge.child_job_id) == edge_before
        assert job is not None and (job.state, job.ownership_generation, job.worker_token) == job_before
        assert db.scalar(select(func.count()).select_from(AgentExecutionCheckpoint)) == checkpoint_count
        assert db.scalar(select(DailyPolicyLimit.used_today).where(
            DailyPolicyLimit.action_type == "agent_delegate"
        )) == quota_before == 1


@pytest.mark.parametrize("limit", [25, 100, 125])
def test_child_admission_uses_configured_pending_limit_at_and_over_boundary(delegation_db, monkeypatch, limit: int) -> None:
    import app.agents.delegation as delegation_module

    monkeypatch.setattr(delegation_module, "get_settings", lambda: SimpleNamespace(job_max_pending=limit))
    registry, _, _, context, reservation, fence, cursor, _, _, _ = _running_parent(delegation_db)
    with delegation_db() as db:
        for index in range(limit - 1):
            db.add(BackgroundJob(
                owner_id="owner", job_type="agent_task_execution", resource_key=f"filler-{index}",
                input_json="{}", state="queued", scheduled_at=utcnow(), attempt_count=0,
                max_attempts=1, retry_safe=False, idempotency_key=f"filler-{index:08d}",
            ))
        db.commit()
    admitted = admit_children(
        delegation_db, parent_context=context, parent_reservation=reservation, parent_fence=fence,
        parent_step_id=0, expected_checkpoint_version=cursor.version, request_key=f"delegate-cap-ok-{limit}",
        children=(ChildAdmission("orbit.child", 1, "Fits exactly at the configured limit."),), registry=registry,
    )
    assert len(admitted.children) == 1
    with delegation_db() as db:
        assert db.scalar(select(func.count()).select_from(BackgroundJob).where(
            BackgroundJob.owner_id == "owner", BackgroundJob.state.in_(("queued", "running", "retry_wait")),
        )) == limit

    registry, _, _, context, reservation, fence, cursor, _, _, _ = _running_parent(delegation_db)
    with delegation_db() as db:
        # The running parent plus `limit` fillers means yielding one child would
        # exceed the configured post-yield queue size by exactly one.
        for index in range(limit):
            db.add(BackgroundJob(
                owner_id="owner", job_type="agent_task_execution", resource_key=f"reject-{limit}-{index}",
                input_json="{}", state="queued", scheduled_at=utcnow(), attempt_count=0,
                max_attempts=1, retry_safe=False, idempotency_key=f"reject-{limit}-{index:08d}",
            ))
        db.commit()
        checkpoint_count = db.scalar(select(func.count()).select_from(AgentExecutionCheckpoint))
        quota_before = db.scalar(select(DailyPolicyLimit.used_today).where(
            DailyPolicyLimit.action_type == "agent_delegate"
        ))
    with pytest.raises(DelegationAdmissionError, match="queue is full"):
        admit_children(
            delegation_db, parent_context=context, parent_reservation=reservation, parent_fence=fence,
            parent_step_id=0, expected_checkpoint_version=cursor.version, request_key=f"delegate-cap-no-{limit}",
            children=(ChildAdmission("orbit.child", 1, "Must not overfill the queue."),), registry=registry,
        )
    with delegation_db() as db:
        assert db.scalar(select(func.count()).select_from(AgentDelegationRequest)) == 1
        assert db.scalar(select(func.count()).select_from(AgentDelegation)) == 1
        assert db.scalar(select(func.count()).select_from(AgentExecutionCheckpoint)) == checkpoint_count
        assert db.scalar(select(DailyPolicyLimit.used_today).where(
            DailyPolicyLimit.action_type == "agent_delegate"
        )) == quota_before
        assert db.get(AgentTask, context.task_id).status == "running"
        assert db.get(BackgroundJob, fence.job_id).state == "running"


def test_concurrent_child_admissions_are_serialized_at_configured_capacity(delegation_db, monkeypatch) -> None:
    import app.agents.delegation as delegation_module

    monkeypatch.setattr(delegation_module, "get_settings", lambda: SimpleNamespace(job_max_pending=2))
    first = _running_parent(delegation_db)
    second = _running_parent(delegation_db)

    def submit(parent, request_key: str):
        registry, _, _, context, reservation, fence, cursor, *_ = parent
        return admit_children(
            delegation_db, parent_context=context, parent_reservation=reservation, parent_fence=fence,
            parent_step_id=0, expected_checkpoint_version=cursor.version, request_key=request_key,
            children=(ChildAdmission("orbit.child", 1, "Concurrent bounded admission."),), registry=registry,
        )

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(lambda args: submit(*args), [(first, "delegate-cap-race-01"), (second, "delegate-cap-race-02")]))
    assert len(results) == 2
    with delegation_db() as db:
        assert db.scalar(select(func.count()).select_from(BackgroundJob).where(
            BackgroundJob.owner_id == "owner", BackgroundJob.state.in_(("queued", "running", "retry_wait")),
        )) == 2
        assert db.scalar(select(func.count()).select_from(AgentDelegation)) == 2
        assert db.scalar(select(DailyPolicyLimit.used_today).where(
            DailyPolicyLimit.action_type == "agent_delegate"
        )) == 2


def test_queue_rejection_rolls_back_child_quota_checkpoint_and_parent_yield(delegation_db) -> None:
    registry, _, _, context, reservation, fence, cursor, *_ = _running_parent(delegation_db)
    engine = delegation_db.kw["bind"]
    with engine.begin() as connection:
        connection.exec_driver_sql(
            "CREATE TRIGGER reject_parent_yield BEFORE UPDATE OF state ON background_jobs "
            "WHEN NEW.state = 'waiting_children' BEGIN SELECT RAISE(ABORT, 'injected yield failure'); END"
        )
    with delegation_db() as db:
        before_versions = db.scalar(select(func.count()).select_from(AgentExecutionCheckpoint))
        quota_before = db.scalar(select(DailyPolicyLimit.used_today).where(
            DailyPolicyLimit.action_type == "agent_delegate"
        ))
    with pytest.raises(Exception, match="injected yield failure"):
        admit_children(
            delegation_db, parent_context=context, parent_reservation=reservation, parent_fence=fence,
            parent_step_id=0, expected_checkpoint_version=cursor.version, request_key="delegate-rollback-001",
            children=(ChildAdmission("orbit.child", 1, "Rollback all admission writes."),), registry=registry,
        )
    with delegation_db() as db:
        assert db.scalar(select(func.count()).select_from(AgentDelegationRequest)) == 0
        assert db.scalar(select(func.count()).select_from(AgentDelegation)) == 0
        assert db.scalar(select(func.count()).select_from(AgentTask)) == 1
        assert db.scalar(select(func.count()).select_from(AgentExecution)) == 1
        assert db.scalar(select(func.count()).select_from(BackgroundJob)) == 1
        assert db.scalar(select(func.count()).select_from(AgentExecutionCheckpoint)) == before_versions
        assert db.scalar(select(DailyPolicyLimit.used_today).where(
            DailyPolicyLimit.action_type == "agent_delegate"
        )) == quota_before == 0
        assert db.get(AgentTask, context.task_id).status == "running"
        assert db.get(BackgroundJob, fence.job_id).state == "running"


def test_valid_nested_parent_lineage_is_proven_by_canonical_edge(delegation_db) -> None:
    registry, context, reservation, fence, cursor, first_child, _ = _running_nested_parent(delegation_db)
    result = admit_children(
        delegation_db, parent_context=context, parent_reservation=reservation, parent_fence=fence,
        parent_step_id=0, expected_checkpoint_version=cursor.version, request_key="nested-grandchild-01",
        children=(ChildAdmission("orbit.grandchild", 1, "Bounded grandchild."),), registry=registry,
    )
    with delegation_db() as db:
        parent = db.get(AgentExecution, context.execution_id)
        root_edge = db.get(AgentDelegation, first_child.delegation_id)
        grandchild_edge = db.get(AgentDelegation, result.children[0].delegation_id)
        assert parent is not None and parent.status == "waiting_children"
        assert root_edge is not None and root_edge.child_execution_id == parent.id
        assert grandchild_edge is not None
        assert grandchild_edge.parent_execution_id == parent.id
        assert grandchild_edge.root_execution_id == root_edge.root_execution_id
        assert grandchild_edge.depth == 2
    replay = admit_children(
        delegation_db, parent_context=context, parent_reservation=reservation, parent_fence=fence,
        parent_step_id=0, expected_checkpoint_version=cursor.version, request_key="nested-grandchild-01",
        children=(ChildAdmission("orbit.grandchild", 1, "Bounded grandchild."),), registry=registry,
    )
    assert replay.replayed and replay.children == result.children
    with delegation_db() as db:
        assert db.scalar(select(func.count()).select_from(AgentDelegationRequest)) == 2
        assert db.scalar(select(DailyPolicyLimit.used_today).where(
            DailyPolicyLimit.action_type == "agent_delegate"
        )) == 2


@pytest.mark.parametrize("corruption", ["cancelled", "missing", "mismatched"])
def test_nested_replay_rejects_invalid_incoming_lineage_without_mutation(delegation_db, corruption: str) -> None:
    registry, context, reservation, fence, cursor, incoming_child, _root_context = _running_nested_parent(delegation_db)
    request_key = f"nested-replay-lineage-{corruption}"
    children = (ChildAdmission("orbit.grandchild", 1, "Replay must prove its incoming lineage."),)
    admitted = admit_children(
        delegation_db, parent_context=context, parent_reservation=reservation, parent_fence=fence,
        parent_step_id=0, expected_checkpoint_version=cursor.version, request_key=request_key,
        children=children, registry=registry,
    )

    with delegation_db() as db:
        incoming_edge = db.get(AgentDelegation, incoming_child.delegation_id)
        assert incoming_edge is not None
        if corruption == "cancelled":
            incoming_edge.status = "cancelled"
        elif corruption == "missing":
            db.delete(incoming_edge)
        else:
            incoming_edge.root_execution_id = context.execution_id
        db.commit()

    before_replay = _protected_state_snapshot(delegation_db)
    with pytest.raises(DelegationAdmissionError):
        admit_children(
            delegation_db, parent_context=context, parent_reservation=reservation, parent_fence=fence,
            parent_step_id=0, expected_checkpoint_version=cursor.version, request_key=request_key,
            children=children, registry=registry,
        )

    assert admitted.children
    assert _protected_state_snapshot(delegation_db) == before_replay


@pytest.mark.parametrize(
    "corruption",
    [
        "missing", "wrong_parent", "wrong_child_execution", "wrong_root", "cross_owner", "wrong_depth",
        "stale_status", "failed_status", "expired_status", "running_edge_status",
        "wrong_child_job_generation", "inconsistent_checkpoint",
    ],
)
def test_nested_admission_rejects_invalid_persisted_parent_edge_without_mutation(delegation_db, corruption: str) -> None:
    registry, context, reservation, fence, cursor, first_child, root_context = _running_nested_parent(delegation_db)
    with delegation_db() as db:
        edge = db.get(AgentDelegation, first_child.delegation_id)
        assert edge is not None
        if corruption == "missing":
            db.delete(edge)
        elif corruption == "wrong_parent":
            edge.parent_execution_id = context.execution_id
        elif corruption == "wrong_child_execution":
            edge.child_execution_id = root_context.execution_id
        elif corruption == "wrong_root":
            edge.root_execution_id = context.execution_id
        elif corruption == "cross_owner":
            edge.owner_id = "different-owner"
        elif corruption == "wrong_depth":
            edge.depth += 1
        elif corruption == "stale_status":
            edge.status = "cancelled"
        elif corruption == "failed_status":
            edge.status = "failed"
        elif corruption == "expired_status":
            edge.status = "expired"
        elif corruption == "running_edge_status":
            edge.status = "running"
        elif corruption == "wrong_child_job_generation":
            child_job = db.get(BackgroundJob, edge.child_job_id)
            assert child_job is not None
            child_job.ownership_generation = 5
        elif corruption == "inconsistent_checkpoint":
            edge.parent_checkpoint_version += 1
        db.commit()

    before = _protected_state_snapshot(delegation_db)
    with pytest.raises((DelegationAdmissionError, ExecutionFenceLost)):
        admit_children(
            delegation_db, parent_context=context, parent_reservation=reservation, parent_fence=fence,
            parent_step_id=0, expected_checkpoint_version=cursor.version,
            request_key=f"nested-reject-{corruption}",
            children=(ChildAdmission("orbit.grandchild", 1, "Must be rejected."),), registry=registry,
        )
    with delegation_db() as db:
        parent = db.get(AgentExecution, context.execution_id)
        task = db.get(AgentTask, context.task_id)
        job = db.get(BackgroundJob, fence.job_id)
        assert parent is not None and parent.status == "running" and parent.checkpoint_version == cursor.version
        assert task is not None and task.status == "running" and task.last_execution_id == context.execution_id
        expected_job_generation = 5 if corruption == "wrong_child_job_generation" else fence.generation
        assert job is not None and job.state == "running" and job.ownership_generation == expected_job_generation
        assert db.scalar(select(func.count()).select_from(AgentDelegationRequest)) == 1
        assert db.scalar(select(func.count()).select_from(AgentExecutionCheckpoint)) == 3
        assert db.scalar(select(DailyPolicyLimit.used_today).where(
            DailyPolicyLimit.action_type == "agent_delegate"
        )) == 1
    assert _protected_state_snapshot(delegation_db) == before


def test_running_nested_admission_allows_independent_task_reservation_generation(delegation_db) -> None:
    registry, context, reservation, old_fence, cursor, _child, _root_context = _running_nested_parent(delegation_db)
    with delegation_db() as db:
        execution = db.get(AgentExecution, context.execution_id)
        job = db.get(BackgroundJob, old_fence.job_id)
        assert execution is not None and job is not None
        previous = db.scalar(select(AgentExecutionCheckpoint).where(
            AgentExecutionCheckpoint.execution_id == execution.id,
            AgentExecutionCheckpoint.version == cursor.version,
        ))
        assert previous is not None
        execution.ownership_generation = 2
        execution.checkpoint_version = cursor.version + 1
        job.ownership_generation = 2
        db.add(AgentExecutionCheckpoint(
            owner_id=previous.owner_id, job_id=previous.job_id, task_id=previous.task_id,
            execution_id=previous.execution_id, version=cursor.version + 1,
            ownership_generation=2, reservation_generation=reservation.generation,
            phase=previous.phase, next_step_index=previous.next_step_index,
            active_step_id=previous.active_step_id, task_steps_sha256=previous.task_steps_sha256,
        ))
        db.commit()
    fence = JobLeaseFence(
        delegation_db, job_id=old_fence.job_id, owner_id=old_fence.owner_id,
        worker_token=old_fence.worker_token, generation=2, lease_seconds=120,
    )
    fence.bind_task_reservation(reservation)
    result = admit_children(
        delegation_db, parent_context=context, parent_reservation=reservation, parent_fence=fence,
        parent_step_id=0, expected_checkpoint_version=cursor.version + 1,
        request_key="nested-generation-independent-01",
        children=(ChildAdmission("orbit.grandchild", 1, "Task and job generations differ validly."),),
        registry=registry,
    )
    assert result.children


def test_legacy_identity_manifest_replay_requires_initial_zero_generations(delegation_db) -> None:
    registry, context, reservation, fence, cursor, result = _admit_two_children(
        delegation_db, request_key="legacy-generation-manifest-01",
    )
    with delegation_db() as db:
        request = db.get(AgentDelegationRequest, result.request_id)
        assert request is not None and request.child_manifest_json is not None
        manifest = json.loads(request.child_manifest_json)
        for child in manifest:
            child.pop("admission_generations")
        db.execute(text("DROP TRIGGER agent_delegation_requests_no_update"))
        db.execute(
            text("UPDATE agent_delegation_requests SET child_manifest_json = :manifest WHERE id = :request_id"),
            {"manifest": json.dumps(manifest, sort_keys=True, separators=(",", ":")), "request_id": result.request_id},
        )
        db.commit()
    before = _protected_state_snapshot(delegation_db)
    replay = admit_children(
        delegation_db, parent_context=context, parent_reservation=reservation, parent_fence=fence,
        parent_step_id=0, expected_checkpoint_version=cursor.version,
        request_key="legacy-generation-manifest-01",
        children=(ChildAdmission("orbit.child", 1, "First ordered child."),
                  ChildAdmission("orbit.sibling", 1, "Second ordered child.")),
        registry=registry,
    )
    assert replay.replayed and replay.children == result.children
    assert _protected_state_snapshot(delegation_db) == before


@pytest.mark.parametrize(
    "corruption",
    [
        "missing", "wrong_execution", "wrong_job", "wrong_task", "wrong_owner",
        "wrong_ownership_generation", "wrong_reservation_generation", "stale_version",
        "invalid_phase", "malformed_digest", "duplicate_version",
    ],
)
def test_running_child_replay_rejects_invalid_checkpoint_provenance_without_mutation(
    delegation_db, corruption: str,
) -> None:
    registry, context, reservation, fence, cursor, result = _admit_two_children(
        delegation_db, request_key=f"running-checkpoint-{corruption}-01",
    )
    child = result.children[0]
    _make_child_running_with_checkpoint(delegation_db, child)
    _drop_checkpoint_guards(delegation_db, drop_version_index=corruption == "duplicate_version")

    with delegation_db() as db:
        task = db.get(AgentTask, child.task_id)
        execution = db.get(AgentExecution, child.execution_id)
        checkpoint = db.scalar(select(AgentExecutionCheckpoint).where(
            AgentExecutionCheckpoint.execution_id == child.execution_id,
        ))
        assert task is not None and execution is not None and checkpoint is not None
        if corruption == "missing":
            db.delete(checkpoint)
        elif corruption == "wrong_execution":
            checkpoint.execution_id = result.children[1].execution_id
        elif corruption == "wrong_job":
            checkpoint.job_id = fence.job_id
        elif corruption == "wrong_task":
            checkpoint.task_id = context.task_id
        elif corruption == "wrong_owner":
            checkpoint.owner_id = "another-owner"
        elif corruption == "wrong_ownership_generation":
            checkpoint.ownership_generation = 2
        elif corruption == "wrong_reservation_generation":
            checkpoint.reservation_generation = 2
        elif corruption == "stale_version":
            checkpoint.version = 0
        elif corruption == "invalid_phase":
            checkpoint.phase = "waiting_child"
        elif corruption == "malformed_digest":
            checkpoint.task_steps_sha256 = "not-a-valid-task-digest"
        elif corruption == "duplicate_version":
            db.add(AgentExecutionCheckpoint(
                owner_id=checkpoint.owner_id, job_id=checkpoint.job_id, task_id=checkpoint.task_id,
                execution_id=checkpoint.execution_id, version=checkpoint.version,
                ownership_generation=checkpoint.ownership_generation,
                reservation_generation=checkpoint.reservation_generation, phase=checkpoint.phase,
                next_step_index=checkpoint.next_step_index, active_step_id=checkpoint.active_step_id,
                task_steps_sha256=checkpoint.task_steps_sha256,
            ))
        db.commit()

    before = _protected_state_snapshot(delegation_db)
    with pytest.raises(DelegationAdmissionError):
        admit_children(
            delegation_db, parent_context=context, parent_reservation=reservation, parent_fence=fence,
            parent_step_id=0, expected_checkpoint_version=cursor.version,
            request_key=f"running-checkpoint-{corruption}-01",
            children=(
                ChildAdmission("orbit.child", 1, "First ordered child."),
                ChildAdmission("orbit.sibling", 1, "Second ordered child."),
            ), registry=registry,
        )
    assert _protected_state_snapshot(delegation_db) == before


@pytest.mark.parametrize("phase", ["ready", "attempt_started", "dispatching", "step_completed"])
def test_running_child_replay_accepts_checkpoint_from_supported_live_phase(delegation_db, phase: str) -> None:
    registry, context, reservation, fence, cursor, result = _admit_two_children(
        delegation_db, request_key=f"running-checkpoint-valid-{phase}-01",
    )
    _make_child_running_with_checkpoint(delegation_db, result.children[0], phase=phase)
    before = _protected_state_snapshot(delegation_db)
    replay = admit_children(
        delegation_db, parent_context=context, parent_reservation=reservation, parent_fence=fence,
        parent_step_id=0, expected_checkpoint_version=cursor.version,
        request_key=f"running-checkpoint-valid-{phase}-01",
        children=(
            ChildAdmission("orbit.child", 1, "First ordered child."),
            ChildAdmission("orbit.sibling", 1, "Second ordered child."),
        ), registry=registry,
    )
    assert replay.replayed and replay.children == result.children
    assert _protected_state_snapshot(delegation_db) == before


def test_nested_admission_rejects_running_parent_without_checkpoint(delegation_db) -> None:
    registry, context, reservation, fence, cursor, child, _root_context = _running_nested_parent(delegation_db)
    _drop_checkpoint_guards(delegation_db)
    with delegation_db() as db:
        checkpoint = db.scalar(select(AgentExecutionCheckpoint).where(
            AgentExecutionCheckpoint.execution_id == child.execution_id,
        ))
        assert checkpoint is not None
        db.delete(checkpoint)
        db.commit()
    before = _protected_state_snapshot(delegation_db)
    with pytest.raises((DelegationAdmissionError, ExecutionFenceLost)):
        admit_children(
            delegation_db, parent_context=context, parent_reservation=reservation, parent_fence=fence,
            parent_step_id=0, expected_checkpoint_version=cursor.version,
            request_key="nested-missing-running-checkpoint-01",
            children=(ChildAdmission("orbit.grandchild", 1, "Must not be admitted."),), registry=registry,
        )
    assert _protected_state_snapshot(delegation_db) == before


def _admit_two_children(delegation_db, *, request_key: str):
    registry, _, _, context, reservation, fence, cursor, *_ = _running_parent(delegation_db, sibling=True)
    result = admit_children(
        delegation_db, parent_context=context, parent_reservation=reservation, parent_fence=fence,
        parent_step_id=0, expected_checkpoint_version=cursor.version, request_key=request_key,
        children=(
            ChildAdmission("orbit.child", 1, "First ordered child."),
            ChildAdmission("orbit.sibling", 1, "Second ordered child."),
        ), registry=registry,
    )
    return registry, context, reservation, fence, cursor, result


def test_nested_admission_rejects_persisted_batch_hash_mismatch_without_mutation(delegation_db) -> None:
    registry, context, reservation, fence, cursor, child, _ = _running_nested_parent(delegation_db)
    with delegation_db() as db:
        task = db.get(AgentTask, child.task_id)
        assert task is not None
        task.objective = "Changed after the immutable request was recorded."
        db.commit()
    before = _protected_state_snapshot(delegation_db)
    with pytest.raises(DelegationAdmissionError, match="hash|content|provenance"):
        admit_children(
            delegation_db, parent_context=context, parent_reservation=reservation, parent_fence=fence,
            parent_step_id=0, expected_checkpoint_version=cursor.version, request_key="nested-hash-check-01",
            children=(ChildAdmission("orbit.grandchild", 1, "Must not be admitted."),), registry=registry,
        )
    assert _protected_state_snapshot(delegation_db) == before


@pytest.mark.parametrize(
    "corruption",
    [
        "objective", "missing_edge", "unexpected_edge", "duplicate_child_agent", "reordered",
        "wrong_parent", "cross_owner", "wrong_root", "wrong_depth", "wrong_request_step",
        "wrong_checkpoint", "wrong_child_execution", "wrong_definition_version",
        "replace_child_task_identity", "widened_provider", "widened_tool_categories", "implicit_context",
        "cancelled_edge", "failed_edge", "expired_edge", "running_edge", "mixed_edge_states",
        "retry_wait_child", "cancel_requested_child", "expired_child_lease",
        "job_generation", "execution_generation", "both_generations", "reservation_generation",
        "stale_generation", "missing_generation_pin", "malformed_generation_pin",
    ],
)
def test_idempotent_replay_rejects_corrupt_batch_without_mutation(delegation_db, corruption: str) -> None:
    registry, context, reservation, fence, cursor, result = _admit_two_children(
        delegation_db, request_key="integrity-replay-request-01",
    )
    with delegation_db() as db:
        edges = list(db.scalars(select(AgentDelegation).where(
            AgentDelegation.request_id == result.request_id,
        ).order_by(AgentDelegation.child_ordinal)).all())
        assert len(edges) == 2
        if corruption == "objective":
            task = db.get(AgentTask, edges[0].child_task_id)
            assert task is not None
            task.objective = "Hash no longer matches persisted child content."
        elif corruption == "missing_edge":
            db.delete(edges[0])
        elif corruption == "unexpected_edge":
            original = edges[0]
            task_id, job_id, execution_id, edge_id = (f"unexpected-{uuid4()}" for _ in range(4))
            child_task = AgentTask(
                id=task_id, owner_id=original.owner_id, agent_id=original.child_agent_id,
                registry_version=original.definition_version, definition_fingerprint=original.definition_fingerprint,
                privacy_ceiling=original.privacy_ceiling, objective="Unexpected third child.", status="planned",
                steps_json="[]", result_summary="", requires_approval=False, last_execution_id=execution_id,
            )
            child_job = BackgroundJob(
                id=job_id, owner_id=original.owner_id, job_type="delegated_agent_task_execution",
                resource_key=task_id, input_json=json.dumps({"task_id": task_id, "approval_ids": []}, separators=(",", ":")),
                state="queued", scheduled_at=utcnow(), attempt_count=0, max_attempts=1, retry_safe=False,
                idempotency_key=f"delegation:{result.request_id}:2",
            )
            child_execution = AgentExecution(
                id=execution_id, owner_id=original.owner_id, agent_id=original.child_agent_id,
                registry_version=original.definition_version, definition_fingerprint=original.definition_fingerprint,
                privacy_ceiling=original.privacy_ceiling, parent_execution_id=original.parent_execution_id,
                root_execution_id=original.root_execution_id, delegation_depth=original.depth,
                task_id=task_id, job_id=job_id, status="admitted", checkpoint_version=0, ownership_generation=0,
            )
            extra_edge = AgentDelegation(
                id=edge_id, owner_id=original.owner_id, request_id=original.request_id, child_ordinal=2,
                root_execution_id=original.root_execution_id, parent_execution_id=original.parent_execution_id,
                parent_task_id=original.parent_task_id, parent_step_id=original.parent_step_id,
                parent_checkpoint_version=original.parent_checkpoint_version, child_task_id=task_id,
                child_job_id=job_id, child_execution_id=execution_id, child_agent_id=original.child_agent_id,
                definition_version=original.definition_version, definition_fingerprint=original.definition_fingerprint,
                depth=original.depth, effective_tool_categories_json=original.effective_tool_categories_json,
                effective_tool_ids_json=original.effective_tool_ids_json, provider_preference=original.provider_preference,
                privacy_ceiling=original.privacy_ceiling, context_access="none", status="admitted", created_at=utcnow(),
            )
            db.add_all([child_task, child_job, child_execution])
            db.flush()
            db.add(extra_edge)
        elif corruption == "duplicate_child_agent":
            edges[1].child_agent_id = edges[0].child_agent_id
        elif corruption == "reordered":
            edges[0].child_ordinal = 2
            db.flush()
            edges[1].child_ordinal = 0
            db.flush()
            edges[0].child_ordinal = 1
        elif corruption == "wrong_parent":
            edges[0].parent_execution_id = edges[1].child_execution_id
        elif corruption == "cross_owner":
            edges[0].owner_id = "another-owner"
        elif corruption == "wrong_root":
            edges[0].root_execution_id = edges[1].child_execution_id
        elif corruption == "wrong_depth":
            edges[0].depth += 1
        elif corruption == "wrong_request_step":
            edges[0].parent_step_id += 1
        elif corruption == "wrong_checkpoint":
            edges[0].parent_checkpoint_version += 1
        elif corruption == "wrong_child_execution":
            edges[0].child_execution_id = context.execution_id
        elif corruption == "replace_child_task_identity":
            edges[0].child_task_id = context.task_id
        elif corruption == "wrong_definition_version":
            edges[0].definition_version += 1
        elif corruption == "widened_provider":
            edges[0].provider_preference = "cloud"
        elif corruption == "widened_tool_categories":
            edges[0].effective_tool_categories_json = '["filesystem"]'
        elif corruption == "implicit_context":
            edges[0].context_access = "shared"
        elif corruption == "cancelled_edge":
            # Exact M1.6 regression: the parent stays yielded but the edge is terminal.
            edges[0].status = "cancelled"
        elif corruption == "failed_edge":
            edges[0].status = "failed"
        elif corruption == "expired_edge":
            edges[0].status = "expired"
        elif corruption == "running_edge":
            # M1 has no edge-running transition; child execution remains disabled.
            edges[0].status = "running"
        elif corruption == "mixed_edge_states":
            edges[1].status = "cancelled"
        elif corruption == "retry_wait_child":
            child_job = db.get(BackgroundJob, edges[0].child_job_id)
            assert child_job is not None
            transition_job(db, child_job, "running", event_type="test_claim_child")
            db.flush()
            transition_job(db, child_job, "retry_wait", event_type="test_retry_child")
            child_job.next_retry_at = utcnow() + timedelta(seconds=5)
        elif corruption == "cancel_requested_child":
            child_job = db.get(BackgroundJob, edges[0].child_job_id)
            assert child_job is not None
            child_job.cancellation_requested_at = utcnow()
        elif corruption == "expired_child_lease":
            child_job = db.get(BackgroundJob, edges[0].child_job_id)
            assert child_job is not None
            child_job.state = "running"
            child_job.worker_token = "stale-child-worker"
            child_job.ownership_generation = 1
            child_job.lease_expires_at = utcnow() - timedelta(seconds=1)
            child_execution = db.get(AgentExecution, edges[0].child_execution_id)
            child_task = db.get(AgentTask, edges[0].child_task_id)
            assert child_execution is not None and child_task is not None
            child_execution.status = "running"
            child_execution.ownership_generation = 1
            child_task.status = "running"
            child_task.execution_owner_id = edges[0].owner_id
            child_task.execution_token = "stale-child-reservation"
            child_task.execution_generation = 1
            child_task.execution_lease_expires_at = utcnow() - timedelta(seconds=1)
        elif corruption in {
            "job_generation", "execution_generation", "both_generations", "reservation_generation", "stale_generation",
        }:
            child_job = db.get(BackgroundJob, edges[0].child_job_id)
            child_execution = db.get(AgentExecution, edges[0].child_execution_id)
            child_task = db.get(AgentTask, edges[0].child_task_id)
            assert child_job is not None and child_execution is not None and child_task is not None
            changed_generation = -1 if corruption == "stale_generation" else 5
            if corruption in {"job_generation", "both_generations", "stale_generation"}:
                child_job.ownership_generation = changed_generation
            if corruption in {"execution_generation", "both_generations"}:
                child_execution.ownership_generation = changed_generation
            if corruption == "reservation_generation":
                child_task.execution_generation = changed_generation
        elif corruption in {"missing_generation_pin", "malformed_generation_pin"}:
            request = db.get(AgentDelegationRequest, result.request_id)
            assert request is not None and request.child_manifest_json is not None
            manifest = json.loads(request.child_manifest_json)
            if corruption == "missing_generation_pin":
                del manifest[0]["admission_generations"]["execution"]
            else:
                manifest[0]["admission_generations"]["job"] = "0"
            db.execute(text("DROP TRIGGER agent_delegation_requests_no_update"))
            db.execute(
                text("UPDATE agent_delegation_requests SET child_manifest_json = :manifest WHERE id = :request_id"),
                {"manifest": json.dumps(manifest, sort_keys=True, separators=(",", ":")), "request_id": result.request_id},
            )
        db.commit()

    before = _protected_state_snapshot(delegation_db)
    with pytest.raises(DelegationAdmissionError):
        admit_children(
            delegation_db, parent_context=context, parent_reservation=reservation, parent_fence=fence,
            parent_step_id=0, expected_checkpoint_version=cursor.version, request_key="integrity-replay-request-01",
            children=(
                ChildAdmission("orbit.child", 1, "First ordered child."),
                ChildAdmission("orbit.sibling", 1, "Second ordered child."),
            ), registry=registry,
        )
    assert _protected_state_snapshot(delegation_db) == before


def test_valid_concurrent_replay_returns_complete_batch_without_double_charge(delegation_db) -> None:
    registry, context, reservation, fence, cursor, result = _admit_two_children(
        delegation_db, request_key="integrity-concurrent-replay-01",
    )

    def replay():
        return admit_children(
            delegation_db, parent_context=context, parent_reservation=reservation, parent_fence=fence,
            parent_step_id=0, expected_checkpoint_version=cursor.version,
            request_key="integrity-concurrent-replay-01",
            children=(
                ChildAdmission("orbit.child", 1, "First ordered child."),
                ChildAdmission("orbit.sibling", 1, "Second ordered child."),
            ), registry=registry,
        )

    before = _protected_state_snapshot(delegation_db)
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(lambda _: replay(), range(2)))
    assert all(item.replayed and item.children == result.children for item in results)
    assert _protected_state_snapshot(delegation_db) == before


def test_integrity_failure_during_new_admission_rolls_back_all_protected_state(delegation_db) -> None:
    registry, _, _, context, reservation, fence, cursor, *_ = _running_parent(delegation_db)
    engine = delegation_db.kw["bind"]
    with engine.begin() as connection:
        connection.exec_driver_sql(
            "CREATE TRIGGER reject_delegation_edge BEFORE INSERT ON agent_delegations "
            "BEGIN SELECT RAISE(ABORT, 'injected edge failure'); END"
        )
    before = _protected_state_snapshot(delegation_db)
    with pytest.raises(Exception, match="injected edge failure"):
        admit_children(
            delegation_db, parent_context=context, parent_reservation=reservation, parent_fence=fence,
            parent_step_id=0, expected_checkpoint_version=cursor.version, request_key="integrity-rollback-01",
            children=(ChildAdmission("orbit.child", 1, "Rollback this batch."),), registry=registry,
        )
    assert _protected_state_snapshot(delegation_db) == before


def test_legacy_m1_request_without_identity_manifest_migrates_and_fails_closed(delegation_db) -> None:
    registry, _, _, context, reservation, fence, cursor, *_ = _running_parent(delegation_db)
    admitted = admit_children(
        delegation_db, parent_context=context, parent_reservation=reservation, parent_fence=fence,
        parent_step_id=0, expected_checkpoint_version=cursor.version, request_key="legacy-manifest-test-01",
        children=(ChildAdmission("orbit.child", 1, "Legacy manifest migration test."),), registry=registry,
    )
    engine = delegation_db.kw["bind"]
    with engine.begin() as connection:
        connection.exec_driver_sql("DROP TRIGGER agent_delegation_requests_no_update")
        connection.exec_driver_sql("DROP TRIGGER agent_delegation_requests_no_delete")
        connection.exec_driver_sql("ALTER TABLE agent_delegation_requests DROP COLUMN child_manifest_json")

    init_db(engine)
    init_db(engine)
    with delegation_db() as db:
        columns = {row[1] for row in db.connection().exec_driver_sql(
            "PRAGMA table_info(agent_delegation_requests)",
        ).all()}
        assert "child_manifest_json" in columns
        request = db.get(AgentDelegationRequest, admitted.request_id)
        assert request is not None and request.child_manifest_json is None

    before = _protected_state_snapshot(delegation_db)
    with pytest.raises(DelegationAdmissionError, match="manifest"):
        admit_children(
            delegation_db, parent_context=context, parent_reservation=reservation, parent_fence=fence,
            parent_step_id=0, expected_checkpoint_version=cursor.version, request_key="legacy-manifest-test-01",
            children=(ChildAdmission("orbit.child", 1, "Legacy manifest migration test."),), registry=registry,
        )
    assert _protected_state_snapshot(delegation_db) == before


def test_pre_m1_historical_schema_migrates_without_rewriting_records(tmp_path: Path) -> None:
    """Exercise init_db against DDL exported from the committed pre-M1 revision."""
    engine = create_db_engine(f"sqlite:///{tmp_path / 'pre_m1_migration.db'}")
    fixture_path = Path(__file__).parent / "fixtures" / "pre_m1_durable_schema_eb6d089.sql"
    fixture_sql = fixture_path.read_text(encoding="utf-8")
    assert "root_execution_id" not in fixture_sql
    assert "delegation_request_id" not in fixture_sql
    raw = engine.raw_connection()
    try:
        raw.executescript(fixture_sql)
        raw.commit()
    finally:
        raw.close()

    with engine.begin() as connection:
        connection.exec_driver_sql(
            "INSERT INTO conversations (id, owner_id, title, language, is_private, created_at, updated_at) "
            "VALUES ('legacy-conversation', 'owner', 'Legacy thread', 'en', 0, CURRENT_TIMESTAMP, CURRENT_TIMESTAMP)"
        )
        connection.exec_driver_sql(
            "INSERT INTO messages (id, conversation_id, role, content, provider, model, latency_ms, created_at) "
            "VALUES ('legacy-message', 'legacy-conversation', 'user', 'Preserve this message', 'local', 'legacy', 1, CURRENT_TIMESTAMP)"
        )
        connection.exec_driver_sql(
            "INSERT INTO memories (id, owner_id, memory_type, content, tags, importance, is_private, memory_key, "
            "source_conversation_id, source_message_id, created_at, updated_at, expires_at) "
            "VALUES ('legacy-memory', 'owner', 'fact', 'Preserve this memory', '', 3, 1, 'legacy.fact', "
            "'legacy-conversation', 'legacy-message', CURRENT_TIMESTAMP, CURRENT_TIMESTAMP, NULL)"
        )
        for job_id, task_id in (("legacy-root-job", "legacy-root-task"), ("legacy-orphan-job", "legacy-orphan-task")):
            connection.exec_driver_sql(
                "INSERT INTO background_jobs (id, owner_id, job_type, resource_key, input_json, state, created_at, "
                "updated_at, scheduled_at, started_at, completed_at, attempt_count, max_attempts, next_retry_at, "
                "lease_expires_at, cancellation_requested_at, worker_token, ownership_generation, retry_safe, "
                "error_classification, error_summary, idempotency_key) VALUES (?, 'owner', 'agent_task_execution', ?, '{}', "
                "'succeeded', CURRENT_TIMESTAMP, CURRENT_TIMESTAMP, CURRENT_TIMESTAMP, CURRENT_TIMESTAMP, CURRENT_TIMESTAMP, "
                "1, 3, NULL, NULL, NULL, NULL, 1, 0, '', '', ?)",
                (job_id, task_id, f"idempotency-{job_id}"),
            )
        for task_id, execution_id, objective in (
            ("legacy-root-task", "legacy-root-exec", "Preserve root task"),
            ("legacy-orphan-task", "legacy-orphan-exec", "Preserve unproven ancestry"),
        ):
            connection.exec_driver_sql(
                "INSERT INTO agent_tasks (id, owner_id, agent_id, registry_version, definition_fingerprint, "
                "privacy_ceiling, objective, status, steps_json, result_summary, requires_approval, execution_owner_id, "
                "execution_token, execution_generation, execution_lease_expires_at, last_execution_id, created_at, updated_at) "
                "VALUES (?, 'owner', 'orbit.generalist', 1, 'legacy-fingerprint', 'local_only', ?, 'completed', '[]', "
                "'legacy result', 0, NULL, NULL, 0, NULL, ?, CURRENT_TIMESTAMP, CURRENT_TIMESTAMP)",
                (task_id, objective, execution_id),
            )
        connection.exec_driver_sql(
            "INSERT INTO agent_executions (id, owner_id, agent_id, registry_version, definition_fingerprint, "
            "privacy_ceiling, parent_execution_id, task_id, job_id, status, checkpoint_version, ownership_generation, "
            "error_classification, created_at, started_at, completed_at) VALUES "
            "('legacy-root-exec', 'owner', 'orbit.generalist', 1, 'legacy-fingerprint', 'local_only', NULL, "
            "'legacy-root-task', 'legacy-root-job', 'succeeded', 1, 1, '', CURRENT_TIMESTAMP, CURRENT_TIMESTAMP, CURRENT_TIMESTAMP)"
        )
        connection.exec_driver_sql(
            "INSERT INTO agent_executions (id, owner_id, agent_id, registry_version, definition_fingerprint, "
            "privacy_ceiling, parent_execution_id, task_id, job_id, status, checkpoint_version, ownership_generation, "
            "error_classification, created_at, started_at, completed_at) VALUES "
            "('legacy-orphan-exec', 'owner', 'orbit.generalist', 1, 'legacy-fingerprint', 'local_only', 'missing-parent', "
            "'legacy-orphan-task', 'legacy-orphan-job', 'failed', 1, 1, 'legacy', CURRENT_TIMESTAMP, CURRENT_TIMESTAMP, CURRENT_TIMESTAMP)"
        )
        for checkpoint_id, task_id, execution_id, job_id in (
            ("legacy-root-checkpoint", "legacy-root-task", "legacy-root-exec", "legacy-root-job"),
            ("legacy-orphan-checkpoint", "legacy-orphan-task", "legacy-orphan-exec", "legacy-orphan-job"),
        ):
            connection.exec_driver_sql(
                "INSERT INTO agent_execution_checkpoints (id, owner_id, job_id, task_id, execution_id, version, "
                "ownership_generation, reservation_generation, phase, next_step_index, active_step_id, task_steps_sha256, created_at) "
                "VALUES (?, 'owner', ?, ?, ?, 1, 1, 1, 'terminal', 0, NULL, ?, CURRENT_TIMESTAMP)",
                (checkpoint_id, job_id, task_id, execution_id, "a" * 64),
            )
        connection.exec_driver_sql(
            "INSERT INTO tool_executions (id, tool_name, input_json, output_json, approval_status, execution_status, "
            "agent_execution_id, created_at) VALUES ('legacy-tool-audit', 'system_status', '{}', '{}', 'auto', 'success', "
            "'legacy-root-exec', CURRENT_TIMESTAMP)"
        )
        connection.exec_driver_sql(
            "INSERT INTO background_job_events (id, job_id, owner_id, event_type, detail, created_at) "
            "VALUES ('legacy-job-event', 'legacy-root-job', 'owner', 'succeeded', 'legacy event', CURRENT_TIMESTAMP)"
        )

    init_db(engine)
    init_db(engine)
    with engine.connect() as connection:
        assert connection.exec_driver_sql(
            "SELECT root_execution_id FROM agent_executions WHERE id='legacy-root-exec'"
        ).scalar_one() == "legacy-root-exec"
        assert connection.exec_driver_sql(
            "SELECT delegation_depth FROM agent_executions WHERE id='legacy-root-exec'"
        ).scalar_one() == 0
        orphan = connection.exec_driver_sql(
            "SELECT parent_execution_id, root_execution_id, delegation_depth FROM agent_executions "
            "WHERE id='legacy-orphan-exec'"
        ).one()
        assert orphan == ("missing-parent", None, 0)
        assert connection.exec_driver_sql(
            "SELECT root_execution_id FROM agent_executions WHERE id='legacy-orphan-exec' "
            "AND root_execution_id=(SELECT id FROM agent_executions WHERE id='legacy-orphan-exec' "
            "AND root_execution_id=id AND delegation_depth=0)"
        ).first() is None
        assert connection.exec_driver_sql(
            "SELECT objective, last_execution_id FROM agent_tasks WHERE id='legacy-root-task'"
        ).one() == ("Preserve root task", "legacy-root-exec")
        assert connection.exec_driver_sql(
            "SELECT content FROM messages WHERE id='legacy-message'"
        ).scalar_one() == "Preserve this message"
        assert connection.exec_driver_sql(
            "SELECT content, source_message_id FROM memories WHERE id='legacy-memory'"
        ).one() == ("Preserve this memory", "legacy-message")
        assert connection.exec_driver_sql(
            "SELECT agent_execution_id FROM tool_executions WHERE id='legacy-tool-audit'"
        ).scalar_one() == "legacy-root-exec"
        assert connection.exec_driver_sql(
            "SELECT detail FROM background_job_events WHERE id='legacy-job-event'"
        ).scalar_one() == "legacy event"
        assert connection.exec_driver_sql(
            "SELECT delegation_request_id FROM agent_execution_checkpoints WHERE id='legacy-root-checkpoint'"
        ).scalar_one() is None
        assert connection.exec_driver_sql("PRAGMA foreign_key_check").all() == []
        execution_indexes = {row[1] for row in connection.exec_driver_sql("PRAGMA index_list(agent_executions)")}
        checkpoint_indexes = {row[1] for row in connection.exec_driver_sql("PRAGMA index_list(agent_execution_checkpoints)")}
        delegation_indexes = {row[1] for row in connection.exec_driver_sql("PRAGMA index_list(agent_delegations)")}
        assert "ix_agent_executions_root_execution_id" in execution_indexes
        assert "uq_agent_execution_checkpoint_version" in checkpoint_indexes
        assert "ix_agent_execution_checkpoints_delegation_request_id" in checkpoint_indexes
        unique_delegation_columns = {
            tuple(
                column[2]
                for column in connection.exec_driver_sql(f"PRAGMA index_info('{index[1]}')").all()
            )
            for index in connection.exec_driver_sql("PRAGMA index_list(agent_delegations)").all()
            if index[2]
        }
        assert ("child_execution_id",) in unique_delegation_columns
        assert ("child_task_id",) in unique_delegation_columns
        assert ("child_job_id",) in unique_delegation_columns
        assert {row[2] for row in connection.exec_driver_sql("PRAGMA foreign_key_list(agent_delegations)")} >= {
            "agent_executions", "agent_tasks", "background_jobs", "agent_delegation_requests",
        }
        checkpoint_fks = connection.exec_driver_sql("PRAGMA foreign_key_list(agent_execution_checkpoints)").all()
        assert any(row[2] == "agent_delegation_requests" and row[3] == "delegation_request_id" for row in checkpoint_fks)
        # SQLite cannot add the self-FK to this existing table via ALTER TABLE;
        # the M1 runtime lineage checks must therefore remain authoritative.
        assert not any(row[3] == "root_execution_id" for row in connection.exec_driver_sql("PRAGMA foreign_key_list(agent_executions)"))
        assert connection.exec_driver_sql("SELECT COUNT(*) FROM agent_tasks").scalar_one() == 2
        assert connection.exec_driver_sql("SELECT COUNT(*) FROM agent_executions").scalar_one() == 2
        assert connection.exec_driver_sql("SELECT COUNT(*) FROM background_jobs").scalar_one() == 2
        assert connection.exec_driver_sql("SELECT COUNT(*) FROM agent_execution_checkpoints").scalar_one() == 2
    engine.dispose()

