from __future__ import annotations

import json
import asyncio
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import pytest
from sqlalchemy import func, select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import sessionmaker

from app.agents.decomposition import TaskDecompositionError, build_decomposition_plan
from app.agents.plan_approval import (
    PlanApprovalError,
    decide_decomposition_plan,
    persist_proposed_plan_approval,
)
from app.agents.plan_execution import decomposition_execution_status
from app.agents.recovery import (
    AgentRecoveryError,
    admit_recovery,
    assess_failure,
    decide_recovery,
)
from app.agents.replanning import (
    PlanReplanningError,
    _change_summary,
    propose_decomposition_revision,
)
from app.agents.registry import (
    DEFAULT_AGENT_DEFINITIONS,
    KNOWN_CAPABILITIES,
    AgentRegistry,
    get_agent_registry,
    intersect_agent_permissions,
)
from app.core.database import create_db_engine, init_db
from app.jobs.service import JobConflictError, JobService
from app.jobs.delegated_claims import DelegatedChildClaimError, claim_delegated_child_job
from app.jobs.worker import JobExecutionError, JobWorker
from app.models.entities import (
    AgentDelegation,
    AgentDelegationRequest,
    AgentExecutionCheckpoint,
    AgentDelegationRequest,
    AgentExecution,
    AgentPlanApproval,
    AgentPlanEvent,
    AgentPlanRevision,
    AgentTask,
    AgentParentResume,
    AgentDelegationJobClaim,
    BackgroundJob,
    DailyPolicyLimit,
)
from app.jobs.service import utcnow
from app.security.emergency_stop import trigger_emergency_stop


def _proposal() -> str:
    return json.dumps([
        {"id": "research", "description": "Research relevant local project files and summarize behavior.",
         "required_capabilities": ["tool.category.files"], "task_type": "research", "depends_on": [],
         "expected_output": "A concise local findings summary."},
        {"id": "implement", "description": "Implement the approved bounded code change from findings.",
         "required_capabilities": ["tool.category.developer"], "task_type": "coding", "depends_on": ["research"],
         "expected_output": "A bounded code change."},
    ])


def _db(tmp_path: Path):
    engine = create_db_engine(f"sqlite:///{tmp_path / 'plan-approval.db'}")
    init_db(engine)
    init_db(engine)
    return engine, sessionmaker(bind=engine, expire_on_commit=False)


def _create_proposed(db, *, owner_id: str = "owner") -> tuple[AgentTask, AgentPlanApproval]:
    registry = get_agent_registry()
    root = registry.resolve("orbit.coordinator")
    permissions = intersect_agent_permissions(
        KNOWN_CAPABILITIES, "auto", root, parent_privacy_ceiling="local_only"
    )
    task_id = str(uuid4())
    plan, fingerprint = build_decomposition_plan(
        db, registry, raw_text=_proposal(), owner_id=owner_id, root_task_id=task_id,
        root_definition=root, root_permissions=permissions,
    )
    task = AgentTask(
        id=task_id, owner_id=owner_id, agent_id=root.agent_id, registry_version=root.version,
        definition_fingerprint=plan["root_agent"]["definition_fingerprint"], privacy_ceiling="local_only",
        routing_task_type="general", decomposition_status="proposed",
        decomposition_json=json.dumps(plan, sort_keys=True, separators=(",", ":")),
        decomposition_fingerprint=fingerprint, objective="Research then implement a bounded change.",
        status="planned", steps_json='[{"id":1,"tool":null,"arguments":{},"status":"pending"}]',
        requires_approval=False,
    )
    db.add(task)
    db.flush()
    approval = persist_proposed_plan_approval(db, task)
    db.commit()
    return task, approval


def _decide(db, task: AgentTask, fingerprint: str, decision: str = "approve", registry=None):
    return decide_decomposition_plan(
        db, task_id=task.id, owner_id=task.owner_id, plan_fingerprint=fingerprint,
        decision=decision, registry=registry or get_agent_registry(),
    )


def _manual_child_router():
    class LocalRouter:
        async def generate_with_offline_fallback(self, _messages, **_options):
            return SimpleNamespace(result=SimpleNamespace(
                text='[{"id":1,"title":"Report","tool":null,"arguments":{},"requires_approval":false}]'
            ))

    return LocalRouter()


def _revision_router(text: str):
    class RevisionRouter:
        calls = 0
        last_messages = None

        async def generate_with_offline_fallback(self, messages, **_options):
            self.calls += 1
            self.last_messages = messages
            return SimpleNamespace(result=SimpleNamespace(text=text))

    return RevisionRouter()


def _revision_proposal(*, capability: str = "tool.category.developer") -> str:
    return json.dumps([{
        "id": "continue",
        "description": "Implement the bounded code change using verified findings.",
        "required_capabilities": [capability],
        "task_type": "coding",
        "depends_on": [],
        "expected_output": "A bounded implementation based on verified findings.",
    }])


def _create_failed_plan(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    *,
    owner_id: str = "replan-owner",
    error_classification: str = "delegated_child_failed",
):
    tmp_path.mkdir(parents=True, exist_ok=True)
    engine, factory = _db(tmp_path)
    with factory() as db:
        task, approval = _create_proposed(db, owner_id=owner_id)
        db.add(DailyPolicyLimit(
            action_type="agent_delegate", max_per_day=10, used_today=0,
            quota_date=utcnow().date().isoformat(), enabled=True,
        ))
        db.commit()
        _decide(db, task, task.decomposition_fingerprint)
        JobService(db, max_pending=10).create_agent_execution(
            owner_id=task.owner_id,
            task_id=task.id,
            approval_ids=[],
            idempotency_key=f"replan-source-{task.id[:12]}",
        )

    def fail_child(_self, *_args, **_kwargs):
        raise JobExecutionError(error_classification, "Child execution failed.")

    monkeypatch.setattr(JobWorker, "_execute_delegated_child_task", fail_child)
    worker = JobWorker(factory, lease_seconds=120, agent_registry=get_agent_registry())
    assert asyncio.run(worker.process_once()) is True
    assert asyncio.run(worker.process_once()) is True
    assert asyncio.run(worker.process_once()) is False
    with factory() as db:
        task = db.get(AgentTask, task.id)
        assert task is not None and task.status == "cancelled"
        assert db.get(AgentPlanApproval, approval.id) is not None
        task_id = task.id
        fingerprint = task.decomposition_fingerprint
    return engine, factory, task_id, fingerprint


def _create_partially_completed_plan(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    engine, factory = _db(tmp_path)
    with factory() as db:
        task, approval = _create_proposed(db, owner_id="replan-results-owner")
        db.add(DailyPolicyLimit(
            action_type="agent_delegate", max_per_day=10, used_today=0,
            quota_date=utcnow().date().isoformat(), enabled=True,
        ))
        db.commit()
        _decide(db, task, task.decomposition_fingerprint)
        JobService(db, max_pending=10).create_agent_execution(
            owner_id=task.owner_id,
            task_id=task.id,
            approval_ids=[],
            idempotency_key=f"replan-results-{task.id[:12]}",
        )

    worker = JobWorker(factory, lease_seconds=120, agent_registry=get_agent_registry())
    monkeypatch.setattr("app.jobs.worker.get_router", _manual_child_router)
    assert asyncio.run(worker.process_once()) is True
    with factory() as db:
        edges = list(db.scalars(select(AgentDelegation).where(
            AgentDelegation.owner_id == task.owner_id,
        ).order_by(AgentDelegation.child_ordinal)).all())
        second_task_id = edges[1].child_task_id

    execute_child = JobWorker._execute_delegated_child_task

    def fail_second(self, payload, session_factory, fence, authorization):
        if authorization.task_id == second_task_id:
            raise JobExecutionError("delegated_child_failed", "Child execution failed.")
        return execute_child(self, payload, session_factory, fence, authorization)

    monkeypatch.setattr(JobWorker, "_execute_delegated_child_task", fail_second)
    assert asyncio.run(worker.process_once()) is True
    assert asyncio.run(worker.process_once()) is True
    assert asyncio.run(worker.process_once()) is False
    with factory() as db:
        source = db.get(AgentTask, task.id)
        assert source is not None and source.status in {"failed", "cancelled"}
        edges = list(db.scalars(select(AgentDelegation).where(
            AgentDelegation.owner_id == task.owner_id,
        ).order_by(AgentDelegation.child_ordinal)).all())
        first_child = db.get(AgentTask, edges[0].child_task_id)
        assert first_child is not None and first_child.status == "completed"
        task_id = source.id
        fingerprint = source.decomposition_fingerprint
    return engine, factory, task_id, fingerprint, edges[0].child_task_id


def test_approval_is_explicit_and_does_not_create_children_or_jobs(tmp_path: Path) -> None:
    engine, factory = _db(tmp_path)
    try:
        with factory() as db:
            task, approval = _create_proposed(db)
            assert approval.status == task.decomposition_status == "proposed"
            assert db.scalar(select(AgentTask.id).where(AgentTask.id != task.id)) is None
            assert db.scalar(select(BackgroundJob.id)) is None
            approved = _decide(db, task, task.decomposition_fingerprint)
            assert approved.status == "approved"
            assert db.get(AgentTask, task.id).decomposition_status == "approved"
            assert db.scalar(select(AgentDelegation.id)) is None
            assert db.scalar(select(AgentExecution.id)) is None
            assert db.scalar(select(BackgroundJob.id)) is None
            events = list(db.scalars(select(AgentPlanEvent).order_by(AgentPlanEvent.created_at)).all())
            assert [event.event_type for event in events] == ["proposed", "approved"]
            assert db.scalar(select(AgentPlanEvent).where(
                AgentPlanEvent.plan_fingerprint == task.decomposition_fingerprint
            )) is not None
            events[0].detail_json = "{}"
            with pytest.raises(IntegrityError, match="append-only"):
                db.commit()
            db.rollback()
    finally:
        engine.dispose()

def test_wrong_owner_fingerprint_and_superseded_registry_fail_closed(tmp_path: Path) -> None:
    engine, factory = _db(tmp_path)
    try:
        with factory() as db:
            task, _approval = _create_proposed(db, owner_id="owner-a")
            with pytest.raises(PlanApprovalError):
                decide_decomposition_plan(
                    db, task_id=task.id, owner_id="owner-b", plan_fingerprint=task.decomposition_fingerprint,
                    decision="approve", registry=get_agent_registry(),
                )
            with pytest.raises(PlanApprovalError, match="fingerprint"):
                _decide(db, task, "0" * 64)
            changed = tuple(
                replace(item, version=item.version + 1) if item.agent_id == "orbit.coordinator" else item
                for item in DEFAULT_AGENT_DEFINITIONS
            )
            with pytest.raises(PlanApprovalError):
                _decide(db, task, task.decomposition_fingerprint, registry=AgentRegistry(changed))
            assert db.get(AgentPlanApproval, db.scalar(select(AgentPlanApproval.id))).status == "proposed"
            assert db.get(AgentTask, task.id).decomposition_status == "proposed"
    finally:
        engine.dispose()


def test_concurrent_duplicate_approval_is_idempotent(tmp_path: Path) -> None:
    engine, factory = _db(tmp_path)
    try:
        with factory() as db:
            task, approval = _create_proposed(db, owner_id="concurrent-owner")
            task_id = task.id
            fingerprint = task.decomposition_fingerprint

        def approve_once():
            with factory() as db:
                return decide_decomposition_plan(
                    db, task_id=task_id, owner_id="concurrent-owner", plan_fingerprint=fingerprint,
                    decision="approve", registry=get_agent_registry(),
                ).id

        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(lambda _index: approve_once(), range(2)))
        assert results == [approval.id, approval.id]
        with factory() as db:
            assert db.scalar(select(func.count()).select_from(AgentPlanEvent).where(
                AgentPlanEvent.event_type == "approved"
            )) == 1
            assert db.get(AgentPlanApproval, approval.id).status == "approved"
    finally:
        engine.dispose()


def test_privacy_mutation_and_expiry_are_rejected_and_expiry_is_persisted(tmp_path: Path) -> None:
    engine, factory = _db(tmp_path)
    try:
        with factory() as db:
            task, approval = _create_proposed(db)
            task.privacy_ceiling = "cloud_allowed"
            db.commit()
            with pytest.raises(PlanApprovalError):
                _decide(db, task, task.decomposition_fingerprint)
            task.privacy_ceiling = "local_only"
            approval.expires_at = datetime.now(timezone.utc) - timedelta(seconds=1)
            db.commit()
            with pytest.raises(PlanApprovalError, match="expired"):
                _decide(db, task, task.decomposition_fingerprint)
            assert db.get(AgentPlanApproval, approval.id).status == "expired"
            assert db.get(AgentTask, task.id).decomposition_status == "expired"
            assert db.scalar(select(AgentPlanEvent).where(AgentPlanEvent.event_type == "expired")) is not None
    finally:
        engine.dispose()


def test_registry_version_change_after_approval_blocks_job_admission(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    engine, factory = _db(tmp_path)
    try:
        with factory() as db:
            task, _approval = _create_proposed(db)
            _decide(db, task, task.decomposition_fingerprint)
            researcher = next(item for item in DEFAULT_AGENT_DEFINITIONS if item.agent_id == "orbit.researcher")
            changed_registry = AgentRegistry((*DEFAULT_AGENT_DEFINITIONS, replace(researcher, version=2)))
            monkeypatch.setattr("app.jobs.service.get_agent_registry", lambda: changed_registry)
            with pytest.raises(JobConflictError, match="stale, expired, or inconsistent"):
                JobService(db).create_agent_execution(
                    owner_id=task.owner_id, task_id=task.id, approval_ids=[], idempotency_key="registry-change-01"
                )
            assert db.scalar(select(BackgroundJob.id)) is None
    finally:
        engine.dispose()


def test_agent_permission_change_after_approval_blocks_job_admission(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    engine, factory = _db(tmp_path)
    try:
        with factory() as db:
            task, _approval = _create_proposed(db)
            _decide(db, task, task.decomposition_fingerprint)
            changed_definitions = tuple(
                replace(
                    item,
                    capabilities=frozenset({"task.plan", "tool.category.utility"}),
                    allowed_tool_categories=frozenset({"utility"}),
                )
                if item.agent_id == "orbit.researcher"
                else item
                for item in DEFAULT_AGENT_DEFINITIONS
            )
            monkeypatch.setattr(
                "app.jobs.service.get_agent_registry",
                lambda: AgentRegistry(changed_definitions),
            )
            with pytest.raises(JobConflictError, match="stale, expired, or inconsistent"):
                JobService(db).create_agent_execution(
                    owner_id=task.owner_id, task_id=task.id, approval_ids=[], idempotency_key="permission-change-01"
                )
            assert db.scalar(select(BackgroundJob.id)) is None
    finally:
        engine.dispose()


def test_expired_approval_cannot_be_admitted_and_expiry_is_persisted(tmp_path: Path) -> None:
    engine, factory = _db(tmp_path)
    try:
        with factory() as db:
            task, approval = _create_proposed(db)
            _decide(db, task, task.decomposition_fingerprint)
            approval.expires_at = datetime.now(timezone.utc) - timedelta(seconds=1)
            db.commit()
            with pytest.raises(JobConflictError, match="expired"):
                JobService(db).create_agent_execution(
                    owner_id=task.owner_id, task_id=task.id, approval_ids=[], idempotency_key="expired-plan-001"
                )
            assert db.get(AgentPlanApproval, approval.id).status == "expired"
            assert db.get(AgentTask, task.id).decomposition_status == "expired"
            assert db.scalar(select(AgentPlanEvent).where(
                AgentPlanEvent.approval_id == approval.id,
                AgentPlanEvent.event_type == "expired",
            )) is not None
            assert db.scalar(select(BackgroundJob.id)) is None
    finally:
        engine.dispose()


def test_modified_persisted_plan_is_rejected_without_state_changes(tmp_path: Path) -> None:
    engine, factory = _db(tmp_path)
    try:
        with factory() as db:
            task, approval = _create_proposed(db)
            changed_plan = json.loads(task.decomposition_json)
            changed_plan["tasks"][0]["description"] = "A modified task outside the approved fingerprint."
            task.decomposition_json = json.dumps(changed_plan, sort_keys=True, separators=(",", ":"))
            db.commit()
            with pytest.raises(PlanApprovalError, match="fingerprint"):
                _decide(db, task, task.decomposition_fingerprint)
            assert db.get(AgentPlanApproval, approval.id).status == "proposed"
            assert db.get(AgentTask, task.id).decomposition_status == "proposed"
            assert db.scalar(select(AgentPlanEvent).where(AgentPlanEvent.event_type == "approved")) is None
    finally:
        engine.dispose()


def test_permission_privacy_change_after_approval_blocks_job_admission(tmp_path: Path) -> None:
    engine, factory = _db(tmp_path)
    try:
        with factory() as db:
            task, approval = _create_proposed(db)
            _decide(db, task, task.decomposition_fingerprint)
            task.privacy_ceiling = "cloud_allowed"
            db.commit()
            with pytest.raises(JobConflictError, match="stale, expired, or inconsistent"):
                JobService(db).create_agent_execution(
                    owner_id=task.owner_id, task_id=task.id, approval_ids=[], idempotency_key="privacy-change-01"
                )
            assert db.get(AgentPlanApproval, approval.id).status == "approved"
            assert db.scalar(select(BackgroundJob.id)) is None
    finally:
        engine.dispose()


def test_emergency_stop_revokes_unadmitted_plan_approval(tmp_path: Path) -> None:
    engine, factory = _db(tmp_path)
    try:
        with factory() as db:
            task, approval = _create_proposed(db)
            trigger_emergency_stop(db, "test stop", "plan approval test")
            with pytest.raises(PlanApprovalError):
                _decide(db, task, task.decomposition_fingerprint)
            assert db.get(AgentPlanApproval, approval.id).status == "revoked"
            assert db.get(AgentTask, task.id).decomposition_status == "revoked"
            event = db.scalar(select(AgentPlanEvent).where(
                AgentPlanEvent.approval_id == approval.id,
                AgentPlanEvent.event_type == "revoked",
            ))
            assert event is not None and json.loads(event.detail_json) == {"reason": "emergency_stop"}
    finally:
        engine.dispose()


def test_emergency_stop_after_approval_blocks_root_job_creation(tmp_path: Path) -> None:
    engine, factory = _db(tmp_path)
    try:
        with factory() as db:
            task, approval = _create_proposed(db)
            _decide(db, task, task.decomposition_fingerprint)
            trigger_emergency_stop(db, "test stop", "after approval")
            with pytest.raises(JobConflictError):
                JobService(db).create_agent_execution(
                    owner_id=task.owner_id, task_id=task.id, approval_ids=[], idempotency_key="stop-plan-0001"
                )
            assert db.get(AgentPlanApproval, approval.id).status == "revoked"
            assert db.get(AgentTask, task.id).decomposition_status == "revoked"
            assert db.scalar(select(BackgroundJob.id)) is None
            assert db.scalar(select(AgentDelegation.id)) is None
    finally:
        engine.dispose()


def test_job_admission_requires_approval_and_is_idempotent_without_child_creation(tmp_path: Path) -> None:
    engine, factory = _db(tmp_path)
    try:
        with factory() as db:
            task, _approval = _create_proposed(db)
            service = JobService(db, max_pending=10)
            with pytest.raises(JobConflictError, match="explicitly approved"):
                service.create_agent_execution(
                    owner_id=task.owner_id, task_id=task.id, approval_ids=[], idempotency_key="plan-run-0001"
                )
            _decide(db, task, task.decomposition_fingerprint)
            root_job = service.create_agent_execution(
                owner_id=task.owner_id, task_id=task.id, approval_ids=[], idempotency_key="plan-run-0001"
            )
            replay = service.create_agent_execution(
                owner_id=task.owner_id, task_id=task.id, approval_ids=[], idempotency_key="plan-run-0001"
            )
            assert replay.id == root_job.id
            assert db.scalar(select(AgentTask.id).where(AgentTask.id != task.id)) is None
            assert db.scalar(select(AgentDelegation.id)) is None
            assert db.scalar(select(AgentExecution.id)) is None
            assert len(list(db.scalars(select(BackgroundJob)).all())) == 1
    finally:
        engine.dispose()


def test_missing_persisted_approval_cannot_admit_a_decomposition_job(tmp_path: Path) -> None:
    engine, factory = _db(tmp_path)
    try:
        with factory() as db:
            task = AgentTask(
                id=str(uuid4()), owner_id="missing-approval-owner", agent_id="orbit.coordinator",
                registry_version=1, definition_fingerprint="0" * 64, privacy_ceiling="local_only",
                decomposition_status="approved", decomposition_json="{}", decomposition_fingerprint="0" * 64,
                objective="Do a bounded plan.", status="planned", steps_json="[]", requires_approval=False,
            )
            db.add(task)
            db.commit()
            with pytest.raises(JobConflictError, match="stale, expired, or inconsistent"):
                JobService(db).create_agent_execution(
                    owner_id=task.owner_id, task_id=task.id, approval_ids=[], idempotency_key="missing-plan-01"
                )
            assert db.scalar(select(BackgroundJob.id)) is None
            assert db.scalar(select(AgentDelegation.id)) is None
    finally:
        engine.dispose()


def test_explicit_root_job_atomically_admits_the_exact_approved_batch(tmp_path: Path) -> None:
    engine, factory = _db(tmp_path)
    try:
        with factory() as db:
            task, approval = _create_proposed(db, owner_id="admission-owner")
            db.add(DailyPolicyLimit(
                action_type="agent_delegate", max_per_day=10, used_today=0,
                quota_date=utcnow().date().isoformat(), enabled=True,
            ))
            db.commit()
            _decide(db, task, task.decomposition_fingerprint)
            root_job = JobService(db, max_pending=10).create_agent_execution(
                owner_id=task.owner_id, task_id=task.id, approval_ids=[], idempotency_key="admit-plan-0001"
            )
        worker = JobWorker(factory, lease_seconds=120, agent_registry=get_agent_registry())
        assert asyncio.run(worker.process_once()) is True
        with factory() as db:
            refreshed_task = db.get(AgentTask, task.id)
            refreshed_approval = db.get(AgentPlanApproval, approval.id)
            assert refreshed_task is not None and refreshed_task.status == "waiting_children"
            assert refreshed_approval is not None and refreshed_approval.admission_request_id
            root_job_row = db.get(BackgroundJob, root_job.id)
            assert root_job_row is not None and root_job_row.state == "waiting_children"
            assert db.scalar(select(AgentDelegationRequest.id).where(
                AgentDelegationRequest.id == refreshed_approval.admission_request_id,
                AgentDelegationRequest.owner_id == task.owner_id,
                AgentDelegationRequest.parent_task_id == task.id,
            )) is not None
            assert db.scalar(select(func.count()).select_from(AgentDelegation).where(
                AgentDelegation.request_id == refreshed_approval.admission_request_id
            )) == 2
            assert db.scalar(select(func.count()).select_from(BackgroundJob).where(
                BackgroundJob.job_type == "delegated_agent_task_execution",
                BackgroundJob.state == "queued",
            )) == 2
            assert db.scalar(select(func.count()).select_from(DailyPolicyLimit).where(
                DailyPolicyLimit.action_type == "agent_delegate", DailyPolicyLimit.used_today == 2
            )) == 1
            assert db.scalar(select(AgentPlanEvent).where(
                AgentPlanEvent.approval_id == approval.id,
                AgentPlanEvent.event_type == "admitted",
            )) is not None
    finally:
        engine.dispose()


def test_admitted_plan_executes_one_dependency_ready_child_at_a_time(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    engine, factory = _db(tmp_path)
    try:
        with factory() as db:
            task, approval = _create_proposed(db, owner_id="sequential-plan-owner")
            db.add(DailyPolicyLimit(
                action_type="agent_delegate", max_per_day=10, used_today=0,
                quota_date=utcnow().date().isoformat(), enabled=True,
            ))
            db.commit()
            _decide(db, task, task.decomposition_fingerprint)
            root_job = JobService(db, max_pending=10).create_agent_execution(
                owner_id=task.owner_id,
                task_id=task.id,
                approval_ids=[],
                idempotency_key="sequential-plan-admit-01",
            )
            plan_items = json.loads(task.decomposition_json)["tasks"]

        registry = get_agent_registry()
        worker = JobWorker(factory, lease_seconds=120, agent_registry=registry)
        monkeypatch.setattr("app.jobs.worker.get_router", _manual_child_router)
        assert asyncio.run(worker.process_once()) is True

        with factory() as db:
            admitted_approval = db.get(AgentPlanApproval, approval.id)
            edges = list(db.scalars(select(AgentDelegation).where(
                AgentDelegation.request_id == admitted_approval.admission_request_id,
            ).order_by(AgentDelegation.child_ordinal)).all())
            assert len(edges) == 2
            with pytest.raises(DelegatedChildClaimError, match="dependencies are incomplete"):
                claim_delegated_child_job(
                    factory,
                    job_id=edges[1].child_job_id,
                    owner_id=task.owner_id,
                    registry=registry,
                )
            status = decomposition_execution_status(db, task_id=task.id, owner_id=task.owner_id)
            assert status["orchestration_status"] == "queued"
            assert status["current_subtask_id"] == plan_items[0]["id"]
            assert [item["status"] for item in status["tasks"]] == ["pending", "pending"]

        assert asyncio.run(worker.process_once()) is True
        with factory() as db:
            status = decomposition_execution_status(db, task_id=task.id, owner_id=task.owner_id)
            parent = db.get(AgentTask, task.id)
            assert status["current_subtask_id"] == plan_items[1]["id"]
            assert [item["status"] for item in status["tasks"]] == ["completed", "pending"]
            assert parent is not None and parent.status == "waiting_children"
            completion_events = list(db.scalars(select(AgentPlanEvent).where(
                AgentPlanEvent.approval_id == approval.id,
                AgentPlanEvent.event_type == "subtask_completed",
            )).all())
            completed_ordinals = sorted(json.loads(event.detail_json)["ordinal"] for event in completion_events)
            assert completed_ordinals == [0]

        assert asyncio.run(worker.process_once()) is True
        with factory() as db:
            completion_events = list(db.scalars(select(AgentPlanEvent).where(
                AgentPlanEvent.approval_id == approval.id,
                AgentPlanEvent.event_type == "subtask_completed",
            )).all())
            completed_ordinals = sorted(json.loads(event.detail_json)["ordinal"] for event in completion_events)
            assert completed_ordinals == [0, 1]
        from app.agents.parent_resumption import reconcile_parent_resumptions

        assert reconcile_parent_resumptions(
            factory,
            registry=registry,
            max_pending=10,
            execution_timeout_seconds=900,
        ) == 1
        assert reconcile_parent_resumptions(
            factory,
            registry=registry,
            max_pending=10,
            execution_timeout_seconds=900,
        ) == 0
        with factory() as db:
            resume = db.scalar(select(AgentParentResume).where(
                AgentParentResume.parent_task_id == task.id,
            ))
            assert resume is not None and resume.state == "queued"
            assert db.get(BackgroundJob, root_job.id).state == "queued"

        assert asyncio.run(worker.process_once()) is True
        assert asyncio.run(worker.process_once()) is False
        with factory() as db:
            status = decomposition_execution_status(db, task_id=task.id, owner_id=task.owner_id)
            assert status["approval_status"] == "approved"
            assert status["orchestration_status"] == "completed"
            assert [item["status"] for item in status["tasks"]] == ["completed", "completed"]
            assert db.get(AgentTask, task.id).status == "completed"
            assert db.get(AgentParentResume, resume.id).state == "succeeded"
            assert db.scalar(select(func.count()).select_from(AgentPlanEvent).where(
                AgentPlanEvent.approval_id == approval.id,
                AgentPlanEvent.event_type == "orchestration_completed",
            )) == 1
    finally:
        engine.dispose()


def test_failed_plan_child_cancels_dependents_and_never_resumes_parent(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    engine, factory = _db(tmp_path)
    try:
        with factory() as db:
            task, approval = _create_proposed(db, owner_id="failed-plan-owner")
            db.add(DailyPolicyLimit(
                action_type="agent_delegate", max_per_day=10, used_today=0,
                quota_date=utcnow().date().isoformat(), enabled=True,
            ))
            db.commit()
            _decide(db, task, task.decomposition_fingerprint)
            JobService(db, max_pending=10).create_agent_execution(
                owner_id=task.owner_id,
                task_id=task.id,
                approval_ids=[],
                idempotency_key="failed-plan-admit-01",
            )

        def fail_child(_self, *_args, **_kwargs):
            raise JobExecutionError("delegated_child_failed", "Child execution failed.")

        monkeypatch.setattr(JobWorker, "_execute_delegated_child_task", fail_child)
        worker = JobWorker(factory, lease_seconds=120, agent_registry=get_agent_registry())
        assert asyncio.run(worker.process_once()) is True
        assert asyncio.run(worker.process_once()) is True
        assert asyncio.run(worker.process_once()) is False

        with factory() as db:
            children = list(db.scalars(select(AgentDelegation).where(
                AgentDelegation.owner_id == task.owner_id,
            ).order_by(AgentDelegation.child_ordinal)).all())
            jobs = [db.get(BackgroundJob, edge.child_job_id) for edge in children]
            assert [job.state for job in jobs if job is not None] == ["failed", "cancelled"]
            assert db.get(AgentTask, task.id).status == "cancelled"
            resume = db.scalar(select(AgentParentResume).where(
                AgentParentResume.parent_task_id == task.id,
            ))
            assert resume is not None and resume.state == "cancelled"
            status = decomposition_execution_status(db, task_id=task.id, owner_id=task.owner_id)
            assert status["orchestration_status"] == "cancelled"
            assert [item["status"] for item in status["tasks"]] == ["failed", "cancelled"]
            assert "dependent" in status["tasks"][1]["safe_failure_explanation"]
            assert db.scalar(select(func.count()).select_from(AgentPlanEvent).where(
                AgentPlanEvent.approval_id == approval.id,
                AgentPlanEvent.event_type == "orchestration_cancelled",
            )) == 1
    finally:
        engine.dispose()


def test_replan_proposal_preserves_verified_results_and_reuses_explicit_approval(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    engine, factory, source_id, fingerprint, completed_child_id = _create_partially_completed_plan(
        tmp_path, monkeypatch
    )
    router = _revision_router(_revision_proposal())
    try:
        with factory() as db:
            revision_task = asyncio.run(propose_decomposition_revision(
                db,
                router,
                task_id=source_id,
                owner_id="replan-results-owner",
                plan_fingerprint=fingerprint,
                request_key="replan-results-request-01",
                reason="The implementation subtask failed; continue from verified research.",
                registry=get_agent_registry(),
            ))
            assert revision_task.decomposition_status == "proposed"
            assert revision_task.status == "planned"
            assert completed_child_id in revision_task.objective
            revision = db.scalar(select(AgentPlanRevision).where(
                AgentPlanRevision.revision_task_id == revision_task.id,
            ))
            assert revision is not None
            assert revision.status == "proposed"
            assert revision.revision_number == 1
            assert revision.parent_task_id == source_id
            assert revision.parent_plan_fingerprint == fingerprint
            change_summary = json.loads(revision.change_summary_json)
            assert len(change_summary["retained"]) == 1
            assert len(json.loads(revision_task.decomposition_json)["tasks"]) == 1
            revision_status = decomposition_execution_status(
                db, task_id=revision_task.id, owner_id="replan-results-owner"
            )
            assert revision_status["revision_number"] == 1
            assert revision_status["parent_task_id"] == source_id
            assert db.scalar(select(AgentPlanEvent.id).where(
                AgentPlanEvent.approval_id == db.scalar(select(AgentPlanApproval.id).where(
                    AgentPlanApproval.root_task_id == source_id,
                )),
                AgentPlanEvent.event_type == "replan_proposed",
            )) is not None
            assert db.scalar(select(AgentDelegationRequest.id).where(
                AgentDelegationRequest.parent_task_id == revision_task.id,
            )) is None
            repeated_after_admission = asyncio.run(propose_decomposition_revision(
                db,
                router,
                task_id=source_id,
                owner_id="replan-results-owner",
                plan_fingerprint=fingerprint,
                request_key="replan-results-request-01",
                reason="The implementation subtask failed; continue from verified research.",
                registry=get_agent_registry(),
            ))
            assert repeated_after_admission.id == revision_task.id
            assert router.calls == 1
            assert db.scalar(select(BackgroundJob.id).where(
                BackgroundJob.resource_key == revision_task.id,
            )) is None

            completed_child = db.get(AgentTask, completed_child_id)
            assert completed_child is not None
            completed_steps = completed_child.steps_json
            completed_child.steps_json = '[{"id":1,"status":"completed","output":"changed after proposal"}]'
            db.commit()
            with pytest.raises(PlanApprovalError, match="provenance"):
                _decide(db, revision_task, revision_task.decomposition_fingerprint)
            completed_child.steps_json = completed_steps
            db.commit()

            persisted_revision_plan = revision_task.decomposition_json
            revision_task.decomposition_json = "{}"
            db.commit()
            with pytest.raises(PlanApprovalError):
                _decide(db, revision_task, revision_task.decomposition_fingerprint)
            revision_task.decomposition_json = persisted_revision_plan
            db.commit()

            repeated = asyncio.run(propose_decomposition_revision(
                db,
                router,
                task_id=source_id,
                owner_id="replan-results-owner",
                plan_fingerprint=fingerprint,
                request_key="replan-results-request-01",
                reason="The implementation subtask failed; continue from verified research.",
                registry=get_agent_registry(),
            ))
            assert repeated.id == revision_task.id
            assert router.calls == 1

            approved = _decide(db, revision_task, revision_task.decomposition_fingerprint)
            assert approved.status == "approved"
            assert db.get(AgentPlanRevision, revision.id).status == "approved"
            assert db.scalar(select(BackgroundJob.id).where(
                BackgroundJob.resource_key == revision_task.id,
            )) is None
            revision_job = JobService(db, max_pending=10).create_agent_execution(
                owner_id="replan-results-owner",
                task_id=revision_task.id,
                approval_ids=[],
                idempotency_key="admit-revised-plan-0001",
            )
            assert revision_job.state == "queued"
            assert db.scalar(select(AgentDelegationRequest.id).where(
                AgentDelegationRequest.parent_task_id == revision_task.id,
            )) is None
    finally:
        engine.dispose()


def test_replan_rejects_wrong_owner_stale_fingerprint_and_tampered_result(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    engine, factory, source_id, fingerprint, completed_child_id = _create_partially_completed_plan(
        tmp_path, monkeypatch
    )
    router = _revision_router(_revision_proposal())
    try:
        with factory() as db:
            with pytest.raises(PlanReplanningError):
                asyncio.run(propose_decomposition_revision(
                    db, router, task_id=source_id, owner_id="other-owner",
                    plan_fingerprint=fingerprint, request_key="wrong-owner-key",
                    reason="Continue the incomplete work.", registry=get_agent_registry(),
                ))
            with pytest.raises(PlanReplanningError, match="terminal"):
                asyncio.run(propose_decomposition_revision(
                    db, router, task_id=source_id, owner_id="replan-results-owner",
                    plan_fingerprint="0" * 64, request_key="stale-fingerprint-key",
                    reason="Continue the incomplete work.", registry=get_agent_registry(),
                ))
            child = db.get(AgentTask, completed_child_id)
            assert child is not None
            child.steps_json = '[{"id":1,"status":"completed","output":"tampered"}]'
            db.commit()
            with pytest.raises(PlanReplanningError, match="provenance"):
                asyncio.run(propose_decomposition_revision(
                    db, router, task_id=source_id, owner_id="replan-results-owner",
                    plan_fingerprint=fingerprint, request_key="tampered-result-key",
                    reason="Continue the incomplete work.", registry=get_agent_registry(),
                ))
            assert router.calls == 0
            source = db.get(AgentTask, source_id)
            assert source is not None
            original_plan = source.decomposition_json
            source.decomposition_json = "{}"
            db.commit()
            with pytest.raises(PlanReplanningError, match="stale"):
                asyncio.run(propose_decomposition_revision(
                    db, router, task_id=source_id, owner_id="replan-results-owner",
                    plan_fingerprint=fingerprint, request_key="modified-plan-key",
                    reason="Continue the incomplete work.", registry=get_agent_registry(),
                ))
            source.decomposition_json = original_plan
            source.privacy_ceiling = "cloud_allowed"
            db.commit()
            with pytest.raises(PlanReplanningError, match="stale"):
                asyncio.run(propose_decomposition_revision(
                    db, router, task_id=source_id, owner_id="replan-results-owner",
                    plan_fingerprint=fingerprint, request_key="privacy-drift-key",
                    reason="Continue the incomplete work.", registry=get_agent_registry(),
                ))
    finally:
        engine.dispose()


def test_replan_fails_closed_for_emergency_stop_registry_drift_and_uncertain_outcomes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    engine, factory, source_id, fingerprint = _create_failed_plan(tmp_path, monkeypatch)
    router = _revision_router(_revision_proposal())
    try:
        with factory() as db:
            trigger_emergency_stop(db, "stop revisions", "replan test")
            with pytest.raises(PlanReplanningError, match="SecurityAuthority"):
                asyncio.run(propose_decomposition_revision(
                    db, router, task_id=source_id, owner_id="replan-owner",
                    plan_fingerprint=fingerprint, request_key="emergency-stop-key",
                    reason="Continue the incomplete work.", registry=get_agent_registry(),
                ))
            assert db.scalar(select(func.count()).select_from(AgentPlanRevision)) == 0
    finally:
        engine.dispose()

    engine, factory, source_id, fingerprint = _create_failed_plan(
        tmp_path / "registry", monkeypatch, owner_id="registry-replan-owner"
    )
    try:
        changed_registry = AgentRegistry(tuple(
            replace(item, version=item.version + 1)
            if item.agent_id == "orbit.coordinator"
            else item
            for item in DEFAULT_AGENT_DEFINITIONS
        ))
        with factory() as db:
            with pytest.raises(PlanReplanningError, match="stale"):
                asyncio.run(propose_decomposition_revision(
                    db, router, task_id=source_id, owner_id="registry-replan-owner",
                    plan_fingerprint=fingerprint, request_key="registry-drift-key",
                    reason="Continue the incomplete work.", registry=changed_registry,
                ))
            assert db.scalar(select(func.count()).select_from(AgentPlanRevision)) == 0
    finally:
        engine.dispose()

    engine, factory, source_id, fingerprint = _create_failed_plan(
        tmp_path / "uncertain", monkeypatch,
        owner_id="uncertain-replan-owner",
        error_classification="delegated_execution_uncertain",
    )
    try:
        with factory() as db:
            with pytest.raises(PlanReplanningError, match="uncertain"):
                asyncio.run(propose_decomposition_revision(
                    db, router, task_id=source_id, owner_id="uncertain-replan-owner",
                    plan_fingerprint=fingerprint, request_key="uncertain-outcome-key",
                    reason="Continue the incomplete work.", registry=get_agent_registry(),
                ))
            assert db.scalar(select(func.count()).select_from(AgentPlanRevision)) == 0
    finally:
        engine.dispose()


def test_replan_revalidates_emergency_stop_after_provider_dispatch(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    engine, factory, source_id, fingerprint = _create_failed_plan(
        tmp_path, monkeypatch, owner_id="concurrent-stop-replan-owner"
    )

    class EmergencyStopRouter:
        calls = 0

        async def generate_with_offline_fallback(self, _messages, **_options):
            self.calls += 1
            with factory() as stop_db:
                trigger_emergency_stop(stop_db, "stop during replan", "concurrency test")
            return SimpleNamespace(result=SimpleNamespace(text=_revision_proposal()))

    router = EmergencyStopRouter()
    try:
        with factory() as db:
            with pytest.raises(PlanReplanningError, match="SecurityAuthority"):
                asyncio.run(propose_decomposition_revision(
                    db,
                    router,
                    task_id=source_id,
                    owner_id="concurrent-stop-replan-owner",
                    plan_fingerprint=fingerprint,
                    request_key="concurrent-stop-replan-01",
                    reason="Continue the incomplete work.",
                    registry=get_agent_registry(),
                ))
            assert router.calls == 1
            reservation = db.scalar(select(AgentPlanRevision).where(
                AgentPlanRevision.parent_task_id == source_id,
            ))
            assert reservation is not None
            assert reservation.status == "failed"
            assert reservation.revision_task_id is None
    finally:
        engine.dispose()


def test_recovery_requires_explicit_approval_and_reuses_m43_plan_admission(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    engine, factory, source_id, fingerprint = _create_failed_plan(
        tmp_path, monkeypatch, owner_id="admitted-recovery-owner"
    )
    router = _revision_router(_revision_proposal())
    try:
        with factory() as db:
            recovery = assess_failure(
                db,
                task_id=source_id,
                owner_id="admitted-recovery-owner",
                registry=get_agent_registry(),
            )
            assert recovery.recommended_action == "replan"
            assert recovery.status == "proposed"
            with pytest.raises(AgentRecoveryError, match="explicit approval"):
                asyncio.run(admit_recovery(
                    db,
                    router,
                    recovery_id=recovery.id,
                    owner_id="admitted-recovery-owner",
                    registry=get_agent_registry(),
                ))
            approved = decide_recovery(
                db,
                recovery_id=recovery.id,
                owner_id="admitted-recovery-owner",
                decision="approve",
                action="replan",
                registry=get_agent_registry(),
            )
            assert approved["status"] == "approved"
            assert approved["admitted_task_id"] is None
            admitted = asyncio.run(admit_recovery(
                db,
                router,
                recovery_id=recovery.id,
                owner_id="admitted-recovery-owner",
                registry=get_agent_registry(),
            ))
            assert admitted["status"] == "admitted"
            assert admitted["admitted_task_id"] is not None
            assert router.calls == 1
            assert db.scalar(select(AgentDelegationRequest.id).where(
                AgentDelegationRequest.parent_task_id == admitted["admitted_task_id"],
            )) is None
            assert db.scalar(select(BackgroundJob.id).where(
                BackgroundJob.resource_key == admitted["admitted_task_id"],
            )) is None
            repeated = asyncio.run(admit_recovery(
                db,
                router,
                recovery_id=recovery.id,
                owner_id="admitted-recovery-owner",
                registry=get_agent_registry(),
            ))
            assert repeated["admitted_task_id"] == admitted["admitted_task_id"]
            assert router.calls == 1
    finally:
        engine.dispose()


def test_emergency_stop_between_recovery_approval_and_admission_blocks_replanning(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    engine, factory, source_id, _fingerprint = _create_failed_plan(
        tmp_path, monkeypatch, owner_id="recovery-stop-owner"
    )
    router = _revision_router(_revision_proposal())
    try:
        with factory() as db:
            recovery = assess_failure(
                db,
                task_id=source_id,
                owner_id="recovery-stop-owner",
                registry=get_agent_registry(),
            )
            decide_recovery(
                db,
                recovery_id=recovery.id,
                owner_id="recovery-stop-owner",
                decision="approve",
                action="replan",
                registry=get_agent_registry(),
            )
            trigger_emergency_stop(db, "stop between recovery gates", "recovery test")
            with pytest.raises(AgentRecoveryError, match="SecurityAuthority"):
                asyncio.run(admit_recovery(
                    db,
                    router,
                    recovery_id=recovery.id,
                    owner_id="recovery-stop-owner",
                    registry=get_agent_registry(),
                ))
            assert router.calls == 0
            assert db.scalar(select(AgentPlanRevision.id).where(
                AgentPlanRevision.parent_task_id == source_id,
            )) is None
    finally:
        engine.dispose()


def test_recovery_admission_respects_the_m43_revision_loop_cap(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    engine, factory, source_id, fingerprint = _create_failed_plan(
        tmp_path, monkeypatch, owner_id="recovery-loop-owner"
    )
    try:
        with factory() as db:
            source = db.get(AgentTask, source_id)
            approval = db.scalar(select(AgentPlanApproval).where(
                AgentPlanApproval.owner_id == "recovery-loop-owner",
                AgentPlanApproval.root_task_id == source_id,
            ))
            assert source is not None and approval is not None
            for number in range(1, 4):
                db.add(AgentPlanRevision(
                    id=str(uuid4()),
                    owner_id="recovery-loop-owner",
                    chain_root_task_id=source_id,
                    parent_task_id=source_id,
                    parent_objective_fingerprint="a" * 64,
                    parent_approval_id=approval.id,
                    revision_task_id=None,
                    revision_number=number,
                    request_key=f"recovery-loop-reservation-{number}",
                    request_fingerprint="b" * 64,
                    parent_plan_fingerprint=fingerprint,
                    plan_fingerprint="",
                    verified_result_manifest_fingerprint="c" * 64,
                    revision_context_fingerprint="d" * 64,
                    deadline_at=utcnow() + timedelta(minutes=30),
                    reason="A bounded prior recovery attempt.",
                    status="failed",
                ))
            db.commit()
            assessment = assess_failure(
                db,
                task_id=source_id,
                owner_id="recovery-loop-owner",
                registry=get_agent_registry(),
            )
            options = {item["action"]: item for item in json.loads(assessment.options_json)}
            assert options["replan"]["available"] is False
            assert options["corrective_task"]["available"] is False
            assert assessment.recommended_action == "human_intervention"
    finally:
        engine.dispose()


def test_replan_rejects_permission_privacy_and_deadline_changes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    engine, factory, source_id, fingerprint = _create_failed_plan(
        tmp_path, monkeypatch, owner_id="policy-replan-owner"
    )
    router = _revision_router(_revision_proposal())
    try:
        changed_registry = AgentRegistry(tuple(
            replace(
                item,
                capabilities=frozenset({"task.plan", "tool.category.utility"}),
                allowed_tool_categories=frozenset({"utility"}),
            )
            if item.agent_id == "orbit.coordinator"
            else item
            for item in DEFAULT_AGENT_DEFINITIONS
        ))
        with factory() as db:
            with pytest.raises(PlanReplanningError, match="stale"):
                asyncio.run(propose_decomposition_revision(
                    db, router, task_id=source_id, owner_id="policy-replan-owner",
                    plan_fingerprint=fingerprint, request_key="permission-drift-key",
                    reason="Continue the incomplete work.", registry=changed_registry,
                ))
            source = db.get(AgentTask, source_id)
            assert source is not None
            source.privacy_ceiling = "cloud_allowed"
            db.commit()
            with pytest.raises(PlanReplanningError, match="stale"):
                asyncio.run(propose_decomposition_revision(
                    db, router, task_id=source_id, owner_id="policy-replan-owner",
                    plan_fingerprint=fingerprint, request_key="privacy-ceiling-key",
                    reason="Continue the incomplete work.", registry=get_agent_registry(),
                ))
            source.privacy_ceiling = "local_only"
            execution = db.get(AgentExecution, source.last_execution_id)
            assert execution is not None
            execution.started_at = datetime.now(timezone.utc) - timedelta(hours=2)
            db.commit()
            with pytest.raises(PlanReplanningError, match="deadline"):
                asyncio.run(propose_decomposition_revision(
                    db, router, task_id=source_id, owner_id="policy-replan-owner",
                    plan_fingerprint=fingerprint, request_key="expired-deadline-key",
                    reason="Continue the incomplete work.", registry=get_agent_registry(),
                ))
            assert db.scalar(select(func.count()).select_from(AgentPlanRevision)) == 0
    finally:
        engine.dispose()


def test_replan_rejects_capability_expansion_and_caps_revision_loops(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    engine, factory, source_id, fingerprint = _create_failed_plan(tmp_path, monkeypatch)
    try:
        with factory() as db:
            unsafe_router = _revision_router(_revision_proposal(capability="tool.category.unknown"))
            with pytest.raises(TaskDecompositionError):
                asyncio.run(propose_decomposition_revision(
                    db, unsafe_router, task_id=source_id, owner_id="replan-owner",
                    plan_fingerprint=fingerprint, request_key="unsupported-capability-key",
                    reason="Continue the incomplete work.", registry=get_agent_registry(),
                ))
            valid_router = _revision_router(_revision_proposal())
            created = []
            for index in range(2):
                created.append(asyncio.run(propose_decomposition_revision(
                    db, valid_router, task_id=source_id, owner_id="replan-owner",
                    plan_fingerprint=fingerprint, request_key=f"bounded-revision-key-{index:02d}",
                    reason="Continue the incomplete work.", registry=get_agent_registry(),
                )))
            assert len({task.id for task in created}) == 2
            with pytest.raises(PlanReplanningError, match="maximum number"):
                asyncio.run(propose_decomposition_revision(
                    db, valid_router, task_id=source_id, owner_id="replan-owner",
                    plan_fingerprint=fingerprint, request_key="bounded-revision-key-04",
                    reason="Continue the incomplete work.", registry=get_agent_registry(),
                ))
            assert valid_router.calls == 2
    finally:
        engine.dispose()


def test_revision_diff_reports_added_removed_modified_and_retained_work() -> None:
    summary = _change_summary(
        [
            {"id": "complete-1", "description": "Research the current module."},
            {"id": "modify-1", "description": "Implement module updates."},
            {"id": "remove-1", "description": "Deploy to production."},
        ],
        [
            SimpleNamespace(
                id="updated",
                description="Implement module updates with regression tests.",
            ),
            SimpleNamespace(id="new", description="Write a concise user guide."),
        ],
        {"complete-1"},
    )
    assert [item["task_id"] for item in summary["retained"]] == ["complete-1"]
    assert [item["task_id"] for item in summary["modified"]] == ["modify-1"]
    assert [item["task_id"] for item in summary["removed"]] == ["remove-1"]
    assert [item["proposal_id"] for item in summary["added"]] == ["new"]


def test_plan_mutation_after_admission_stops_all_unstarted_children(tmp_path: Path) -> None:
    engine, factory = _db(tmp_path)
    try:
        with factory() as db:
            task, _approval = _create_proposed(db, owner_id="stale-plan-owner")
            db.add(DailyPolicyLimit(
                action_type="agent_delegate", max_per_day=10, used_today=0,
                quota_date=utcnow().date().isoformat(), enabled=True,
            ))
            db.commit()
            _decide(db, task, task.decomposition_fingerprint)
            JobService(db, max_pending=10).create_agent_execution(
                owner_id=task.owner_id,
                task_id=task.id,
                approval_ids=[],
                idempotency_key="stale-plan-admit-01",
            )
        worker = JobWorker(factory, lease_seconds=120, agent_registry=get_agent_registry())
        assert asyncio.run(worker.process_once()) is True

        with factory() as db:
            root = db.get(AgentTask, task.id)
            changed_plan = json.loads(root.decomposition_json)
            changed_plan["tasks"][0]["description"] = "Modified after approval."
            root.decomposition_json = json.dumps(changed_plan, sort_keys=True, separators=(",", ":"))
            db.commit()

        assert asyncio.run(worker.process_once()) is False
        with factory() as db:
            children = list(db.scalars(select(AgentDelegation).where(
                AgentDelegation.owner_id == task.owner_id,
            )).all())
            assert children
            assert all(db.get(BackgroundJob, edge.child_job_id).state == "cancelled" for edge in children)
            assert db.get(AgentTask, task.id).status == "failed"
            assert db.scalar(select(AgentDelegationJobClaim.job_id)) is None
            status = decomposition_execution_status(db, task_id=task.id, owner_id=task.owner_id)
            assert status["orchestration_status"] == "blocked"
            assert "could not be verified" in status["safe_failure_explanation"]
    finally:
        engine.dispose()


def test_emergency_stop_cancels_admitted_plan_before_child_execution(tmp_path: Path) -> None:
    engine, factory = _db(tmp_path)
    try:
        with factory() as db:
            task, approval = _create_proposed(db, owner_id="stopped-plan-owner")
            db.add(DailyPolicyLimit(
                action_type="agent_delegate", max_per_day=10, used_today=0,
                quota_date=utcnow().date().isoformat(), enabled=True,
            ))
            db.commit()
            _decide(db, task, task.decomposition_fingerprint)
            JobService(db, max_pending=10).create_agent_execution(
                owner_id=task.owner_id,
                task_id=task.id,
                approval_ids=[],
                idempotency_key="stopped-plan-admit-01",
            )
        worker = JobWorker(factory, lease_seconds=120, agent_registry=get_agent_registry())
        assert asyncio.run(worker.process_once()) is True

        with factory() as db:
            admitted_approval = db.get(AgentPlanApproval, approval.id)
            request_id = admitted_approval.admission_request_id
            trigger_emergency_stop(db, "stop admitted plan", "test owner")

        assert asyncio.run(worker.process_once()) is False
        with factory() as db:
            edges = list(db.scalars(select(AgentDelegation).where(
                AgentDelegation.request_id == request_id,
            )).all())
            assert len(edges) == 2
            assert all(db.get(BackgroundJob, edge.child_job_id).state == "cancelled" for edge in edges)
            assert all(db.get(AgentTask, edge.child_task_id).status == "cancelled" for edge in edges)
            assert db.get(AgentTask, task.id).status == "cancelled"
            status = decomposition_execution_status(db, task_id=task.id, owner_id=task.owner_id)
            assert status["orchestration_status"] == "cancelled"
            assert status["safe_failure_explanation"] == "Execution was stopped by Emergency Stop."
            assert db.scalar(select(func.count()).select_from(AgentPlanEvent).where(
                AgentPlanEvent.approval_id == approval.id,
                AgentPlanEvent.event_type == "orchestration_cancelled",
            )) == 1
    finally:
        engine.dispose()


def test_registry_fingerprint_change_after_admission_blocks_child_execution(tmp_path: Path) -> None:
    engine, factory = _db(tmp_path)
    try:
        with factory() as db:
            task, _approval = _create_proposed(db, owner_id="changed-registry-plan-owner")
            db.add(DailyPolicyLimit(
                action_type="agent_delegate", max_per_day=10, used_today=0,
                quota_date=utcnow().date().isoformat(), enabled=True,
            ))
            db.commit()
            _decide(db, task, task.decomposition_fingerprint)
            JobService(db, max_pending=10).create_agent_execution(
                owner_id=task.owner_id,
                task_id=task.id,
                approval_ids=[],
                idempotency_key="changed-registry-admit-01",
            )
        admission_worker = JobWorker(factory, lease_seconds=120, agent_registry=get_agent_registry())
        assert asyncio.run(admission_worker.process_once()) is True

        researcher = next(item for item in DEFAULT_AGENT_DEFINITIONS if item.agent_id == "orbit.researcher")
        changed_registry = AgentRegistry((*DEFAULT_AGENT_DEFINITIONS, replace(researcher, version=2)))
        changed_worker = JobWorker(factory, lease_seconds=120, agent_registry=changed_registry)
        assert asyncio.run(changed_worker.process_once()) is False

        with factory() as db:
            children = list(db.scalars(select(AgentDelegation).where(
                AgentDelegation.owner_id == task.owner_id,
            )).all())
            assert len(children) == 2
            assert all(db.get(BackgroundJob, edge.child_job_id).state == "cancelled" for edge in children)
            assert all(db.get(AgentExecution, edge.child_execution_id).status == "cancelled" for edge in children)
            status = decomposition_execution_status(db, task_id=task.id, owner_id=task.owner_id)
            assert status["orchestration_status"] == "failed"
            assert status["safe_failure_explanation"]
            assert db.scalar(select(AgentDelegationJobClaim.job_id)) is None
    finally:
        engine.dispose()


def test_admission_failure_rolls_back_plan_binding_children_and_quota(tmp_path: Path) -> None:
    engine, factory = _db(tmp_path)
    try:
        with factory() as db:
            task, approval = _create_proposed(db, owner_id="rollback-owner")
            db.add(DailyPolicyLimit(
                action_type="agent_delegate", max_per_day=10, used_today=0,
                quota_date=utcnow().date().isoformat(), enabled=True,
            ))
            db.commit()
            _decide(db, task, task.decomposition_fingerprint)
            db.connection().exec_driver_sql(
                "CREATE TRIGGER reject_plan_child_edge BEFORE INSERT ON agent_delegations "
                "BEGIN SELECT RAISE(ABORT, 'injected child edge failure'); END"
            )
            JobService(db, max_pending=10).create_agent_execution(
                owner_id=task.owner_id, task_id=task.id, approval_ids=[], idempotency_key="rollback-plan-001"
            )
        worker = JobWorker(factory, lease_seconds=120, agent_registry=get_agent_registry())
        assert asyncio.run(worker.process_once()) is True
        with factory() as db:
            persisted_approval = db.get(AgentPlanApproval, approval.id)
            assert persisted_approval is not None and persisted_approval.status == "approved"
            assert persisted_approval.admission_request_id is None
            assert db.scalar(select(func.count()).select_from(AgentDelegationRequest)) == 0
            assert db.scalar(select(func.count()).select_from(AgentDelegation)) == 0
            assert db.scalar(select(func.count()).select_from(AgentExecution)) == 1
            assert db.scalar(select(func.count()).select_from(AgentTask)) == 1
            assert db.scalar(select(func.count()).select_from(BackgroundJob)) == 1
            assert db.scalar(select(DailyPolicyLimit.used_today).where(
                DailyPolicyLimit.action_type == "agent_delegate"
            )) == 0
            assert db.scalar(select(func.count()).select_from(AgentExecutionCheckpoint).where(
                AgentExecutionCheckpoint.phase == "waiting_child"
            )) == 0
            assert db.get(AgentTask, task.id).status != "waiting_children"
            assert db.scalar(select(AgentExecution.status)) != "waiting_children"
            assert db.execute(text("SELECT count(*) FROM agent_plan_events WHERE event_type = 'admitted'")).scalar_one() == 0
    finally:
        engine.dispose()


def test_reject_and_revoke_lifecycle_is_idempotent_and_terminal(tmp_path: Path) -> None:
    engine, factory = _db(tmp_path)
    try:
        with factory() as db:
            task, approval = _create_proposed(db, owner_id="reject-owner")
            rejected = _decide(db, task, task.decomposition_fingerprint, "reject")
            assert rejected.status == "rejected"
            assert _decide(db, task, task.decomposition_fingerprint, "reject").id == approval.id
            with pytest.raises(PlanApprovalError):
                _decide(db, task, task.decomposition_fingerprint)
        with factory() as db:
            task, approval = _create_proposed(db, owner_id="revoke-owner")
            _decide(db, task, task.decomposition_fingerprint)
            root_job = JobService(db, max_pending=10).create_agent_execution(
                owner_id=task.owner_id, task_id=task.id, approval_ids=[], idempotency_key="revoke-run-0001"
            )
            revoked = _decide(db, task, task.decomposition_fingerprint, "revoke")
            assert revoked.status == "revoked"
            assert db.get(BackgroundJob, root_job.id).state == "cancelled"
            assert db.get(AgentTask, task.id).status == "cancelled"
            with pytest.raises(PlanApprovalError):
                _decide(db, task, task.decomposition_fingerprint)
            assert db.get(AgentPlanApproval, approval.id).admission_request_id is None
    finally:
        engine.dispose()
