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

from app.agents.decomposition import build_decomposition_plan
from app.agents.plan_approval import (
    PlanApprovalError,
    decide_decomposition_plan,
    persist_proposed_plan_approval,
)
from app.agents.plan_execution import decomposition_execution_status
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
            with pytest.raises(PlanApprovalError, match="no longer enabled or registered"):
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
            assert "agent or permission state" in status["safe_failure_explanation"]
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
