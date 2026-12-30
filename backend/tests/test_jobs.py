from __future__ import annotations

import asyncio
import hashlib
import threading
import json
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta, timezone
from pathlib import Path

import pytest
from sqlalchemy import event, func, select, update
from sqlalchemy import text
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.exc import DBAPIError, OperationalError

from app.core.database import create_db_engine, init_db
from app.jobs.service import JobConflictError, JobService, transition_job, utcnow
from app.jobs.fencing import JobLeaseFence
from app.jobs.worker import JobExecutionError, JobWorker
from app.agents.task_reservation import AgentTaskReservation, reserve_agent_task, release_agent_task
from app.agents.orchestrator import AgentOrchestrator
from app.agents.checkpoints import (
    append_background_checkpoint,
    start_or_resume_background_execution,
)
from app.agents.registry import definition_fingerprint, get_agent_registry
from app.intelligence.router import get_router
from app.models.entities import AgentExecution, AgentExecutionCheckpoint, AgentTask, BackgroundJob, BackgroundJobEvent
from app.security.emergency_stop import trigger_emergency_stop
from app.security.approvals import create_approval_request, decide_approval
from app.security.authority import SecurityAuthority
from app.tools.execution_fence import ExecutionFenceLost
from app.tools.execution_fence import ExecutionCancelled, ExecutionTimedOut
from app.tools.registry import ToolRegistry


@pytest.fixture()
def job_db(tmp_path: Path):
    engine = create_db_engine(f"sqlite:///{tmp_path / 'jobs.db'}")
    init_db(engine)
    factory = sessionmaker(bind=engine, autoflush=False, autocommit=False, expire_on_commit=False)
    try:
        yield factory
    finally:
        engine.dispose()


def _agent_task(factory, status: str = "planned") -> AgentTask:
    with factory() as db:
        task = AgentTask(
            objective="Check local time", status=status, steps_json="[]",
            definition_fingerprint=definition_fingerprint(get_agent_registry().resolve("orbit.generalist", 1)),
        )
        db.add(task)
        db.commit()
        db.refresh(task)
        return task


def _job(factory, *, state: str = "queued", retry_safe: bool = False, max_attempts: int = 3) -> str:
    with factory() as db:
        job = BackgroundJob(
            owner_id="owner",
            job_type="test_job",
            resource_key="",
            input_json="{}",
            state=state,
            scheduled_at=utcnow(),
            attempt_count=0,
            max_attempts=max_attempts,
            retry_safe=retry_safe,
            idempotency_key=f"test-key-{time.time_ns()}",
        )
        db.add(job)
        db.commit()
        return job.id


def _running_agent_claim(job_db, task: AgentTask, *, lease_seconds: int = 30, generation: int = 1):
    now = utcnow()
    token = f"test-worker:{time.time_ns()}"
    with job_db() as db:
        job = BackgroundJob(
            owner_id="owner", job_type="agent_task_execution", resource_key=task.id,
            input_json=json.dumps({"task_id": task.id, "approval_ids": []}), state="running",
            scheduled_at=now, attempt_count=generation, max_attempts=3, retry_safe=False,
            worker_token=token, ownership_generation=generation,
            lease_expires_at=now + timedelta(seconds=lease_seconds),
            idempotency_key=f"checkpoint-worker-{time.time_ns()}",
        )
        db.add(job)
        db.commit()
        job_id = job.id
        job_expiry = job.lease_expires_at
    with job_db() as db:
        reservation = reserve_agent_task(
            db, task.id, "owner", lease_seconds=lease_seconds, lease_expires_at=job_expiry
        )
        assert reservation is not None
    fence = JobLeaseFence(
        job_db, job_id=job_id, owner_id="owner", worker_token=token,
        generation=generation, lease_seconds=lease_seconds,
    )
    fence.bind_task_reservation(reservation)
    return job_id, token, reservation, fence


def test_job_create_idempotency_and_active_task_deduplication(job_db) -> None:
    task = _agent_task(job_db)
    service = JobService(job_db())
    try:
        first = service.create_agent_execution(
            owner_id="owner", task_id=task.id, approval_ids=[], idempotency_key="same-request-0001"
        )
        again = service.create_agent_execution(
            owner_id="owner", task_id=task.id, approval_ids=[], idempotency_key="same-request-0001"
        )
        assert first.id == again.id
        with pytest.raises(JobConflictError):
            service.create_agent_execution(
                owner_id="owner", task_id=task.id, approval_ids=[], idempotency_key="different-request-0002"
            )
        with pytest.raises(JobConflictError, match="Idempotency key"):
            service.create_agent_execution(
                owner_id="owner", task_id=task.id, approval_ids=["00000000-0000-0000-0000-000000000001"],
                idempotency_key="same-request-0001",
            )
        assert first.state == "queued"
        assert first.retry_safe is False
        assert json.loads(first.input_json) == {"task_id": task.id, "approval_ids": []}
    finally:
        service.db.close()


def test_job_transitions_reject_terminal_requeue(job_db) -> None:
    job_id = _job(job_db)
    with job_db() as db:
        job = db.get(BackgroundJob, job_id)
        assert job is not None
        transition_job(db, job, "running")
        transition_job(db, job, "succeeded")
        with pytest.raises(JobConflictError):
            transition_job(db, job, "queued")
        db.rollback()


def test_atomic_claim_has_single_winner(job_db) -> None:
    _job(job_db)
    workers = [JobWorker(job_db), JobWorker(job_db)]
    with ThreadPoolExecutor(max_workers=2) as pool:
        claims = list(pool.map(lambda worker: worker._claim_one(), workers))
    winners = [claim for claim in claims if claim is not None]
    assert len(winners) == 1
    with job_db() as db:
        running = db.scalars(select(BackgroundJob).where(BackgroundJob.state == "running")).all()
    assert len(running) == 1
    assert running[0].worker_token == winners[0][1]


def test_concurrent_enqueue_respects_max_pending_one(job_db) -> None:
    tasks = [_agent_task(job_db), _agent_task(job_db)]
    start = threading.Barrier(2)

    def enqueue(index: int) -> str:
        start.wait(timeout=2)
        with job_db() as db:
            try:
                JobService(db, max_pending=1).create_agent_execution(
                    owner_id="owner",
                    task_id=tasks[index].id,
                    approval_ids=[],
                    idempotency_key=f"capacity-safe-{index:04d}",
                )
                return "accepted"
            except JobConflictError:
                return "rejected"

    with ThreadPoolExecutor(max_workers=2) as pool:
        outcomes = list(pool.map(enqueue, range(2)))
    assert sorted(outcomes) == ["accepted", "rejected"]
    with job_db() as db:
        queued = db.scalar(select(BackgroundJob).where(BackgroundJob.state == "queued"))
        count = db.query(BackgroundJob).filter(BackgroundJob.state == "queued").count()
    assert queued is not None
    assert count == 1


def test_agent_task_reservation_has_single_winner_and_fenced_release(job_db) -> None:
    task = _agent_task(job_db)
    start = threading.Barrier(2)

    def reserve(_index: int):
        start.wait(timeout=2)
        with job_db() as db:
            reservation = reserve_agent_task(db, task.id, "owner")
            if reservation is None:
                return None
            return reservation

    with ThreadPoolExecutor(max_workers=2) as pool:
        reservations = list(pool.map(reserve, range(2)))
    winners = [value for value in reservations if value is not None]
    assert len(winners) == 1
    winner = winners[0]
    with job_db() as db:
        old_generation = winner.generation
        row = db.get(AgentTask, task.id)
        assert row is not None
        row.execution_lease_expires_at = utcnow() - timedelta(seconds=1)
        row.status = "planned"  # Simulated explicit owner-reviewed recovery.
        db.commit()
    with job_db() as db:
        newer = reserve_agent_task(db, task.id, "owner")
        assert newer is not None and newer.generation == old_generation + 1
    with job_db() as db:
        assert release_agent_task(db, winner) is False
    with job_db() as db:
        row = db.get(AgentTask, task.id)
        assert row is not None and row.execution_token == newer.token


def test_job_and_task_heartbeat_renew_atomically(job_db) -> None:
    task = _agent_task(job_db)
    job_id, _, reservation, fence = _running_agent_claim(job_db, task, lease_seconds=20)

    assert fence.heartbeat() is True
    with job_db() as db:
        job = db.get(BackgroundJob, job_id)
        current_task = db.get(AgentTask, task.id)
        assert job is not None and current_task is not None
        assert job.lease_expires_at == current_task.execution_lease_expires_at
        assert current_task.execution_token == reservation.token
        assert current_task.execution_generation == reservation.generation


def test_task_reservation_renewal_failure_rolls_back_job_lease(job_db) -> None:
    task = _agent_task(job_db)
    job_id, _, _, fence = _running_agent_claim(job_db, task, lease_seconds=20)
    with job_db() as db:
        current_task = db.get(AgentTask, task.id)
        job = db.get(BackgroundJob, job_id)
        assert current_task is not None and job is not None
        old_job_expiry = job.lease_expires_at
        old_task_expiry = current_task.execution_lease_expires_at
        current_task.status = "planned"  # Force the second CAS in the shared transaction to fail.
        db.commit()

    assert fence.heartbeat() is False
    with job_db() as db:
        job = db.get(BackgroundJob, job_id)
        current_task = db.get(AgentTask, task.id)
        assert job is not None and current_task is not None
        assert job.lease_expires_at == old_job_expiry
        assert current_task.execution_lease_expires_at == old_task_expiry


def test_job_lease_renewal_failure_does_not_renew_task(job_db) -> None:
    task = _agent_task(job_db)
    job_id, _, _, fence = _running_agent_claim(job_db, task, lease_seconds=20)
    with job_db() as db:
        job = db.get(BackgroundJob, job_id)
        current_task = db.get(AgentTask, task.id)
        assert job is not None and current_task is not None
        old_task_expiry = current_task.execution_lease_expires_at
        old_job_expiry = job.lease_expires_at
        job.ownership_generation += 1
        db.commit()
    assert fence.heartbeat() is False
    with job_db() as db:
        current_task = db.get(AgentTask, task.id)
        job = db.get(BackgroundJob, job_id)
        assert current_task is not None and job is not None
        assert current_task.execution_lease_expires_at == old_task_expiry
        assert job.lease_expires_at == old_job_expiry


def test_transient_task_renewal_database_error_rolls_back_both_leases(job_db) -> None:
    task = _agent_task(job_db)
    job_id, _, _, fence = _running_agent_claim(job_db, task, lease_seconds=20)
    engine = job_db.kw["bind"]
    fired = False

    def fail_task_update(_connection, _cursor, statement, parameters, context, executemany) -> None:
        nonlocal fired
        if not fired and statement.lstrip().lower().startswith("update agent_tasks"):
            fired = True
            raise OperationalError(statement, parameters, RuntimeError("injected transient failure"))

    with job_db() as db:
        old_job_expiry = db.get(BackgroundJob, job_id).lease_expires_at
        old_task_expiry = db.get(AgentTask, task.id).execution_lease_expires_at
    event.listen(engine, "before_cursor_execute", fail_task_update)
    try:
        assert fence.heartbeat() is False
    finally:
        event.remove(engine, "before_cursor_execute", fail_task_update)
    with job_db() as db:
        assert db.get(BackgroundJob, job_id).lease_expires_at == old_job_expiry
        assert db.get(AgentTask, task.id).execution_lease_expires_at == old_task_expiry


def test_checkpoint_versions_are_append_only_and_ordered(job_db) -> None:
    task = _agent_task(job_db)
    steps = [{"id": 1, "tool": None, "status": "planned", "arguments": {}}]
    with job_db() as db:
        current = db.get(AgentTask, task.id)
        assert current is not None
        current.steps_json = json.dumps(steps)
        db.commit()
    _, _, reservation, fence = _running_agent_claim(job_db, task, lease_seconds=20)
    definition = get_agent_registry().resolve("orbit.generalist", 1)
    cursor = start_or_resume_background_execution(
        job_db, task_id=task.id, owner_id="owner", reservation=reservation, fence=fence,
        agent_id=definition.agent_id, registry_version=definition.version,
        definition_fingerprint=definition_fingerprint(definition), privacy_ceiling="local_only",
    )
    steps[0]["status"] = "completed"
    cursor = append_background_checkpoint(
        job_db, task_id=task.id, owner_id="owner", reservation=reservation, fence=fence,
        execution_id=cursor.execution_id, expected_version=cursor.version, phase="step_completed",
        next_step_index=1, active_step_id=None, steps_json=json.dumps(steps),
    )
    with job_db() as db:
        rows = db.scalars(
            select(AgentExecutionCheckpoint)
            .where(AgentExecutionCheckpoint.execution_id == cursor.execution_id)
            .order_by(AgentExecutionCheckpoint.version)
        ).all()
        assert [row.version for row in rows] == [1, 2]
        assert rows[-1].next_step_index == 1
        with pytest.raises(DBAPIError):
            db.execute(
                update(AgentExecutionCheckpoint)
                .where(AgentExecutionCheckpoint.id == rows[-1].id)
                .values(phase="ready")
            )
            db.commit()
        db.rollback()


def test_background_execution_identity_resumes_from_checkpoint_after_worker_restart(job_db) -> None:
    task = _agent_task(job_db)
    steps = [
        {"id": 1, "tool": None, "status": "completed", "arguments": {}, "output": {"note": "done"}},
        {"id": 2, "tool": None, "status": "planned", "arguments": {}},
    ]
    with job_db() as db:
        current = db.get(AgentTask, task.id)
        assert current is not None
        current.steps_json = json.dumps(steps, ensure_ascii=False)
        db.commit()
    job_id, old_token, old_reservation, old_fence = _running_agent_claim(job_db, task, lease_seconds=20)
    definition = get_agent_registry().resolve("orbit.generalist", 1)
    fingerprint = definition_fingerprint(definition)
    first = start_or_resume_background_execution(
        job_db, task_id=task.id, owner_id="owner", reservation=old_reservation, fence=old_fence,
        agent_id=definition.agent_id, registry_version=definition.version,
        definition_fingerprint=fingerprint, privacy_ceiling="local_only",
    )
    checkpoint_steps = json.dumps(steps, ensure_ascii=False)
    completed = append_background_checkpoint(
        job_db, task_id=task.id, owner_id="owner", reservation=old_reservation, fence=old_fence,
        execution_id=first.execution_id, expected_version=first.version, phase="step_completed",
        next_step_index=1, active_step_id=None, steps_json=checkpoint_steps,
    )
    now = utcnow()
    with job_db() as db:
        db.execute(
            update(BackgroundJob).where(BackgroundJob.id == job_id).values(lease_expires_at=now - timedelta(seconds=1))
        )
        db.execute(
            update(AgentTask).where(AgentTask.id == task.id).values(
                execution_lease_expires_at=now - timedelta(seconds=1)
            )
        )
        db.commit()

    worker = JobWorker(job_db, lease_seconds=20, jitter=lambda _: 0)
    assert worker.recover_expired_leases(now=now) == 1
    with job_db() as db:
        recovered_job = db.get(BackgroundJob, job_id)
        recovered_task = db.get(AgentTask, task.id)
        recovered_execution = db.get(AgentExecution, first.execution_id)
        assert recovered_job is not None and recovered_job.state == "retry_wait"
        assert recovered_task is not None and recovered_task.status == "planned"
        assert recovered_task.execution_token is None
        assert recovered_execution is not None and recovered_execution.status == "recovery_required"
        recovered_job.next_retry_at = now - timedelta(seconds=1)
        db.commit()

    claimed = worker._claim_one()
    assert claimed is not None
    claimed_job_id, new_token, generation, _ = claimed
    assert claimed_job_id == job_id and new_token != old_token and generation > old_fence.generation
    with job_db() as db:
        current_job = db.get(BackgroundJob, job_id)
        assert current_job is not None and current_job.lease_expires_at is not None
        expiry = current_job.lease_expires_at
    with job_db() as db:
        new_reservation = reserve_agent_task(
            db, task.id, "owner", lease_seconds=20, lease_expires_at=expiry
        )
        assert new_reservation is not None
    new_fence = JobLeaseFence(
        job_db, job_id=job_id, owner_id="owner", worker_token=new_token,
        generation=generation, lease_seconds=20,
    )
    new_fence.bind_task_reservation(new_reservation)
    resumed = start_or_resume_background_execution(
        job_db, task_id=task.id, owner_id="owner", reservation=new_reservation, fence=new_fence,
        agent_id=definition.agent_id, registry_version=definition.version,
        definition_fingerprint=fingerprint, privacy_ceiling="local_only",
    )
    assert resumed.execution_id == first.execution_id
    assert resumed.next_step_index == 1
    assert resumed.version > completed.version
    with pytest.raises(ExecutionFenceLost):
        append_background_checkpoint(
            job_db, task_id=task.id, owner_id="owner", reservation=old_reservation, fence=old_fence,
            execution_id=first.execution_id, expected_version=completed.version, phase="step_completed",
            next_step_index=2, active_step_id=None, steps_json=checkpoint_steps,
        )


def test_real_worker_resumes_same_execution_after_committed_step_checkpoint(job_db, monkeypatch) -> None:
    steps = [
        {"id": 1, "title": "First time read", "tool": "get_time", "arguments": {}, "status": "pending"},
        {"id": 2, "title": "Second time read", "tool": "get_time", "arguments": {}, "status": "pending"},
    ]
    task = _agent_task(job_db)
    with job_db() as db:
        current = db.get(AgentTask, task.id)
        assert current is not None
        current.steps_json = json.dumps(steps)
        db.commit()
        job = JobService(db).create_agent_execution(
            owner_id="owner", task_id=task.id, approval_ids=[],
            idempotency_key="durable-checkpoint-restart-0001",
        )
        job_id = job.id

    dispatches: list[str] = []
    monkeypatch.setattr(
        ToolRegistry, "_dispatch",
        lambda _registry, name, _arguments: (dispatches.append(name) or {"time": "local"}),
    )
    from app.agents import orchestrator as orchestrator_module

    append_checkpoint = orchestrator_module.append_background_checkpoint
    interrupted = {"done": False}

    def interrupt_after_committed_step(*args, **kwargs):
        cursor = append_checkpoint(*args, **kwargs)
        if kwargs.get("phase") == "step_completed" and kwargs.get("next_step_index") == 1 and not interrupted["done"]:
            interrupted["done"] = True
            kwargs["fence"].mark_lost("checkpoint_database_error")
            raise ExecutionFenceLost("Simulated worker loss after durable checkpoint commit.")
        return cursor

    monkeypatch.setattr(orchestrator_module, "append_background_checkpoint", interrupt_after_committed_step)
    first_worker = JobWorker(job_db, lease_seconds=20, jitter=lambda _: 0)
    assert asyncio.run(first_worker.process_once()) is True
    assert dispatches == ["get_time"]

    now = utcnow()
    with job_db() as db:
        job_row = db.get(BackgroundJob, job_id)
        assert job_row is not None and job_row.state == "running"
        execution_id = db.get(AgentTask, task.id).last_execution_id
        assert execution_id is not None
        job_row.lease_expires_at = now - timedelta(seconds=1)
        job_row.next_retry_at = now - timedelta(seconds=1)
        db.commit()
    assert first_worker.recover_expired_leases(now=now) == 1
    with job_db() as db:
        retry = db.get(BackgroundJob, job_id)
        assert retry is not None and retry.state == "retry_wait"
        retry.next_retry_at = now - timedelta(seconds=1)
        db.commit()

    monkeypatch.setattr(orchestrator_module, "append_background_checkpoint", append_checkpoint)
    second_worker = JobWorker(job_db, lease_seconds=20, jitter=lambda _: 0)
    assert asyncio.run(second_worker.process_once()) is True
    assert dispatches == ["get_time", "get_time"]
    with job_db() as db:
        job_row = db.get(BackgroundJob, job_id)
        current_task = db.get(AgentTask, task.id)
        execution = db.get(AgentExecution, execution_id)
        assert job_row is not None and job_row.state == "succeeded"
        assert current_task is not None and current_task.status == "completed"
        assert current_task.last_execution_id == execution_id
        assert execution is not None and execution.status == "succeeded"
        checkpoints = db.scalars(
            select(AgentExecutionCheckpoint)
            .where(AgentExecutionCheckpoint.execution_id == execution_id)
            .order_by(AgentExecutionCheckpoint.version)
        ).all()
        assert [row.phase for row in checkpoints].count("step_completed") == 2
        assert checkpoints[-1].phase == "terminal"


def test_duplicate_resume_attempt_same_generation_has_one_winner(job_db) -> None:
    task = _agent_task(job_db)
    _, _, reservation, fence = _running_agent_claim(job_db, task, lease_seconds=20)
    definition = get_agent_registry().resolve("orbit.generalist", 1)
    arguments = dict(
        session_factory=job_db, task_id=task.id, owner_id="owner", reservation=reservation,
        fence=fence, agent_id=definition.agent_id, registry_version=definition.version,
        definition_fingerprint=definition_fingerprint(definition), privacy_ceiling="local_only",
    )
    start = threading.Barrier(2)

    def resume(_index: int):
        start.wait(timeout=3)
        try:
            return start_or_resume_background_execution(**arguments)
        except ExecutionFenceLost:
            return None

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(resume, range(2)))
    assert sum(result is not None for result in results) == 1
    with job_db() as db:
        assert db.scalar(select(func.count()).select_from(AgentExecution)) == 1
        assert db.scalar(select(func.count()).select_from(AgentExecutionCheckpoint)) == 1


def test_agent_dispatching_checkpoint_is_not_automatically_replayed(job_db) -> None:
    task = _agent_task(job_db)
    steps = [{"id": 1, "tool": "get_time", "status": "running", "arguments": {}}]
    with job_db() as db:
        current = db.get(AgentTask, task.id)
        assert current is not None
        current.steps_json = json.dumps(steps)
        db.commit()
    job_id, _, reservation, fence = _running_agent_claim(job_db, task, lease_seconds=20)
    definition = get_agent_registry().resolve("orbit.generalist", 1)
    cursor = start_or_resume_background_execution(
        job_db, task_id=task.id, owner_id="owner", reservation=reservation, fence=fence,
        agent_id=definition.agent_id, registry_version=definition.version,
        definition_fingerprint=definition_fingerprint(definition), privacy_ceiling="local_only",
    )
    cursor = append_background_checkpoint(
        job_db, task_id=task.id, owner_id="owner", reservation=reservation, fence=fence,
        execution_id=cursor.execution_id, expected_version=cursor.version, phase="dispatching",
        next_step_index=0, active_step_id=1, steps_json=json.dumps(steps),
    )
    now = utcnow()
    with job_db() as db:
        db.execute(update(BackgroundJob).where(BackgroundJob.id == job_id).values(lease_expires_at=now - timedelta(seconds=2)))
        db.execute(update(AgentTask).where(AgentTask.id == task.id).values(execution_lease_expires_at=now - timedelta(seconds=2)))
        db.commit()
    assert JobWorker(job_db).recover_expired_leases(now=now) == 1
    with job_db() as db:
        job = db.get(BackgroundJob, job_id)
        current_task = db.get(AgentTask, task.id)
        execution = db.get(AgentExecution, cursor.execution_id)
        assert job is not None and job.state == "failed"
        assert job.error_classification == "lease_expired_uncertain_checkpoint"
        assert current_task is not None and current_task.status == "failed"
        assert execution is not None and execution.status == "failed"


def test_execution_identity_and_ready_checkpoint_rollback_together_on_commit_failure(job_db) -> None:
    task = _agent_task(job_db)
    _, _, reservation, fence = _running_agent_claim(job_db, task, lease_seconds=20)
    engine = job_db.kw["bind"]
    failed = {"once": False}

    class FailExecutionCommitSession(Session):
        def commit(self) -> None:
            if not failed["once"]:
                failed["once"] = True
                raise OperationalError("ready checkpoint commit probe", {}, RuntimeError("injected failure"))
            super().commit()

    failing_factory = sessionmaker(
        bind=engine, class_=FailExecutionCommitSession, autoflush=False, autocommit=False, expire_on_commit=False,
    )
    definition = get_agent_registry().resolve("orbit.generalist", 1)
    with pytest.raises(ExecutionFenceLost):
        start_or_resume_background_execution(
            failing_factory, task_id=task.id, owner_id="owner", reservation=reservation, fence=fence,
            agent_id=definition.agent_id, registry_version=definition.version,
            definition_fingerprint=definition_fingerprint(definition), privacy_ceiling="local_only",
        )
    with job_db() as db:
        current = db.get(AgentTask, task.id)
        assert current is not None and current.last_execution_id is None
        assert db.scalar(select(func.count()).select_from(AgentExecution)) == 0
        assert db.scalar(select(func.count()).select_from(AgentExecutionCheckpoint)) == 0


def test_real_dispatch_then_missing_completion_checkpoint_is_never_replayed(job_db, monkeypatch) -> None:
    task = _agent_task(job_db)
    steps = [{"id": 1, "title": "Read time", "tool": "get_time", "arguments": {}, "status": "pending"}]
    with job_db() as db:
        current = db.get(AgentTask, task.id)
        assert current is not None
        current.steps_json = json.dumps(steps)
        job = JobService(db).create_agent_execution(
            owner_id="owner", task_id=task.id, approval_ids=[], idempotency_key="crash-after-dispatch-0001",
        )
        job_id = job.id

    dispatches: list[str] = []
    monkeypatch.setattr(ToolRegistry, "_dispatch", lambda _registry, name, _args: (dispatches.append(name) or {"time": "mock"}))
    from app.agents import orchestrator as orchestrator_module

    append_checkpoint = orchestrator_module.append_background_checkpoint

    class InjectedWorkerCrash(BaseException):
        pass

    def crash_before_step_commit(*args, **kwargs):
        if kwargs.get("phase") == "step_completed":
            raise InjectedWorkerCrash()
        return append_checkpoint(*args, **kwargs)

    monkeypatch.setattr(orchestrator_module, "append_background_checkpoint", crash_before_step_commit)
    worker = JobWorker(job_db, lease_seconds=20, jitter=lambda _maximum: 0)
    with pytest.raises(InjectedWorkerCrash):
        asyncio.run(worker.process_once())
    assert dispatches == ["get_time"]

    now = utcnow()
    with job_db() as db:
        job = db.get(BackgroundJob, job_id)
        current = db.get(AgentTask, task.id)
        assert job is not None and current is not None
        job.lease_expires_at = now - timedelta(seconds=1)
        assert current.status == "failed" and current.execution_token is None
        checkpoint = db.scalar(
            select(AgentExecutionCheckpoint)
            .where(AgentExecutionCheckpoint.task_id == task.id)
            .order_by(AgentExecutionCheckpoint.version.desc())
        )
        assert checkpoint is not None and checkpoint.phase == "dispatching"
        db.commit()
    assert worker.recover_expired_leases(now=now) == 1
    assert dispatches == ["get_time"]
    with job_db() as db:
        assert db.get(BackgroundJob, job_id).state == "failed"
        assert db.get(AgentTask, task.id).status == "failed"


def test_dispatch_boundary_crash_before_external_acceptance_is_not_replayed(job_db, monkeypatch) -> None:
    task = _agent_task(job_db)
    with job_db() as db:
        current = db.get(AgentTask, task.id)
        assert current is not None
        current.steps_json = json.dumps([
            {"id": 1, "title": "Read time", "tool": "get_time", "arguments": {}, "status": "pending"},
        ])
        job = JobService(db).create_agent_execution(
            owner_id="owner", task_id=task.id, approval_ids=[], idempotency_key="crash-at-dispatch-boundary-01",
        )
        job_id = job.id
    dispatch_entries: list[str] = []

    class InjectedPreDispatchCrash(BaseException):
        pass

    def crash_at_dispatch(_registry, name, _arguments):
        dispatch_entries.append(name)
        raise InjectedPreDispatchCrash()

    monkeypatch.setattr(ToolRegistry, "_dispatch", crash_at_dispatch)
    worker = JobWorker(job_db, lease_seconds=20, jitter=lambda _maximum: 0)
    with pytest.raises(InjectedPreDispatchCrash):
        asyncio.run(worker.process_once())
    assert dispatch_entries == ["get_time"]
    now = utcnow()
    with job_db() as db:
        job = db.get(BackgroundJob, job_id)
        current = db.get(AgentTask, task.id)
        assert job is not None and current is not None
        job.lease_expires_at = now - timedelta(seconds=1)
        checkpoint = db.scalar(
            select(AgentExecutionCheckpoint)
            .where(AgentExecutionCheckpoint.task_id == task.id)
            .order_by(AgentExecutionCheckpoint.version.desc())
        )
        assert checkpoint is not None and checkpoint.phase == "dispatching"
        db.commit()
    assert worker.recover_expired_leases(now=now) == 1
    assert dispatch_entries == ["get_time"]
    with job_db() as db:
        assert db.get(BackgroundJob, job_id).state == "failed"


def test_terminal_checkpoint_commit_failure_recovers_without_false_success(job_db, monkeypatch) -> None:
    task = _agent_task(job_db)
    with job_db() as db:
        current = db.get(AgentTask, task.id)
        assert current is not None
        current.steps_json = json.dumps([
            {"id": 1, "title": "Read time", "tool": "get_time", "arguments": {}, "status": "pending"},
        ])
        job = JobService(db).create_agent_execution(
            owner_id="owner", task_id=task.id, approval_ids=[], idempotency_key="terminal-checkpoint-failure-01",
        )
        job_id = job.id
    dispatches: list[str] = []
    monkeypatch.setattr(ToolRegistry, "_dispatch", lambda _registry, name, _args: (dispatches.append(name) or {"time": "mock"}))
    from app.agents import orchestrator as orchestrator_module

    append_checkpoint = orchestrator_module.append_background_checkpoint
    engine = job_db.kw["bind"]
    fail_insert = {"active": False, "fired": False}

    def fail_terminal_insert(_connection, _cursor, statement, parameters, _context, _executemany) -> None:
        if (
            fail_insert["active"]
            and not fail_insert["fired"]
            and statement.lstrip().lower().startswith("insert into agent_execution_checkpoints")
        ):
            fail_insert["fired"] = True
            raise OperationalError(statement, parameters, RuntimeError("injected terminal checkpoint failure"))

    def fail_terminal_commit(*args, **kwargs):
        if kwargs.get("phase") == "terminal":
            fail_insert["active"] = True
            try:
                return append_checkpoint(*args, **kwargs)
            finally:
                fail_insert["active"] = False
        return append_checkpoint(*args, **kwargs)

    monkeypatch.setattr(orchestrator_module, "append_background_checkpoint", fail_terminal_commit)
    event.listen(engine, "before_cursor_execute", fail_terminal_insert)
    worker = JobWorker(job_db, lease_seconds=20, jitter=lambda _maximum: 0)
    try:
        assert asyncio.run(worker.process_once()) is True
    finally:
        event.remove(engine, "before_cursor_execute", fail_terminal_insert)
    assert dispatches == ["get_time"]
    with job_db() as db:
        job = db.get(BackgroundJob, job_id)
        current = db.get(AgentTask, task.id)
        assert current is not None and current.last_execution_id is not None
        execution = db.get(AgentExecution, current.last_execution_id)
        assert execution is not None
        latest = db.scalar(
            select(AgentExecutionCheckpoint)
            .where(AgentExecutionCheckpoint.execution_id == execution.id)
            .order_by(AgentExecutionCheckpoint.version.desc())
        )
        assert fail_insert["fired"] is True
        assert job is not None and job.state == "running"
        assert current.status == "planned" and current.execution_token is None
        assert execution.status == "running"
        assert latest is not None and latest.phase == "step_completed"

        now = utcnow()
        job.lease_expires_at = now - timedelta(seconds=1)
        db.commit()
    assert worker.recover_expired_leases(now=now) == 1
    with job_db() as db:
        job = db.get(BackgroundJob, job_id)
        assert job is not None and job.state == "retry_wait"
        job.next_retry_at = now - timedelta(seconds=1)
        db.commit()
    monkeypatch.setattr(orchestrator_module, "append_background_checkpoint", append_checkpoint)
    assert asyncio.run(worker.process_once()) is True
    assert dispatches == ["get_time"]
    with job_db() as db:
        job = db.get(BackgroundJob, job_id)
        current = db.get(AgentTask, task.id)
        assert current is not None and current.last_execution_id is not None
        execution = db.get(AgentExecution, current.last_execution_id)
        assert job is not None and job.state == "succeeded"
        assert current.status == "completed"
        assert execution is not None and execution.status == "succeeded"


@pytest.mark.parametrize("corruption", ["digest", "phase", "task_steps"])
def test_recovery_fails_closed_on_corrupt_checkpoint_metadata(job_db, corruption: str) -> None:
    task = _agent_task(job_db)
    job_id, _, reservation, fence = _running_agent_claim(job_db, task, lease_seconds=20)
    definition = get_agent_registry().resolve("orbit.generalist", 1)
    cursor = start_or_resume_background_execution(
        job_db, task_id=task.id, owner_id="owner", reservation=reservation, fence=fence,
        agent_id=definition.agent_id, registry_version=definition.version,
        definition_fingerprint=definition_fingerprint(definition), privacy_ceiling="local_only",
    )
    now = utcnow()
    with job_db() as db:
        task_row = db.get(AgentTask, task.id)
        execution = db.get(AgentExecution, cursor.execution_id)
        job = db.get(BackgroundJob, job_id)
        assert task_row is not None and execution is not None and job is not None
        db.add(AgentExecutionCheckpoint(
            owner_id="owner", job_id=job_id, task_id=task.id, execution_id=execution.id,
            version=cursor.version + 1, ownership_generation=fence.generation,
            reservation_generation=reservation.generation,
            phase="corrupt" if corruption == "phase" else "ready",
            next_step_index=0, task_steps_sha256=("f" * 64 if corruption == "digest" else hashlib.sha256(
                (task_row.steps_json or "[]").encode("utf-8")
            ).hexdigest()),
            created_at=now,
        ))
        execution.checkpoint_version = cursor.version + 1
        if corruption == "task_steps":
            task_row.steps_json = json.dumps([{"id": 999, "tool": None, "status": "changed"}])
        job.lease_expires_at = now - timedelta(seconds=1)
        task_row.execution_lease_expires_at = now - timedelta(seconds=1)
        db.commit()
    worker = JobWorker(job_db, jitter=lambda _maximum: 0)
    assert worker.recover_expired_leases(now=now) == 1
    with job_db() as db:
        assert db.get(BackgroundJob, job_id).state == "failed"
        assert db.get(AgentTask, task.id).status == "failed"


def test_invalid_checkpoint_cursor_fails_before_any_resume_dispatch(job_db, monkeypatch) -> None:
    task = _agent_task(job_db)
    steps = [{"id": 1, "title": "Read time", "tool": "get_time", "arguments": {}, "status": "pending"}]
    with job_db() as db:
        current = db.get(AgentTask, task.id)
        assert current is not None
        current.steps_json = json.dumps(steps)
        db.commit()
    job_id, _, reservation, fence = _running_agent_claim(job_db, task, lease_seconds=20)
    definition = get_agent_registry().resolve("orbit.generalist", 1)
    cursor = start_or_resume_background_execution(
        job_db, task_id=task.id, owner_id="owner", reservation=reservation, fence=fence,
        agent_id=definition.agent_id, registry_version=definition.version,
        definition_fingerprint=definition_fingerprint(definition), privacy_ceiling="local_only",
    )
    append_background_checkpoint(
        job_db, task_id=task.id, owner_id="owner", reservation=reservation, fence=fence,
        execution_id=cursor.execution_id, expected_version=cursor.version,
        phase="step_completed", next_step_index=99, active_step_id=None, steps_json=json.dumps(steps),
    )
    now = utcnow()
    with job_db() as db:
        db.execute(update(BackgroundJob).where(BackgroundJob.id == job_id).values(
            lease_expires_at=now - timedelta(seconds=1),
        ))
        db.execute(update(AgentTask).where(AgentTask.id == task.id).values(
            execution_lease_expires_at=now - timedelta(seconds=1),
        ))
        db.commit()
    worker = JobWorker(job_db, lease_seconds=20, jitter=lambda _maximum: 0)
    assert worker.recover_expired_leases(now=now) == 1
    with job_db() as db:
        recovered = db.get(BackgroundJob, job_id)
        assert recovered is not None and recovered.state == "retry_wait"
        recovered.next_retry_at = now - timedelta(seconds=1)
        db.commit()
    dispatches: list[str] = []
    monkeypatch.setattr(ToolRegistry, "_dispatch", lambda _registry, name, _args: (dispatches.append(name) or {}))
    assert asyncio.run(worker.process_once()) is True
    assert dispatches == []
    with job_db() as db:
        assert db.get(BackgroundJob, job_id).state == "failed"


def test_checkpoint_versions_reject_stale_append_and_foreign_keys_are_valid(job_db) -> None:
    task = _agent_task(job_db)
    _, _, reservation, fence = _running_agent_claim(job_db, task, lease_seconds=20)
    definition = get_agent_registry().resolve("orbit.generalist", 1)
    cursor = start_or_resume_background_execution(
        job_db, task_id=task.id, owner_id="owner", reservation=reservation, fence=fence,
        agent_id=definition.agent_id, registry_version=definition.version,
        definition_fingerprint=definition_fingerprint(definition), privacy_ceiling="local_only",
    )
    with pytest.raises(ExecutionFenceLost):
        append_background_checkpoint(
            job_db, task_id=task.id, owner_id="owner", reservation=reservation, fence=fence,
            execution_id=cursor.execution_id, expected_version=cursor.version - 1,
            phase="step_completed", next_step_index=1, active_step_id=None, steps_json="[]",
        )
    with job_db() as db:
        db.add(AgentExecutionCheckpoint(
            owner_id="owner", job_id=fence.job_id, task_id=task.id,
            execution_id=cursor.execution_id, version=cursor.version,
            ownership_generation=fence.generation, reservation_generation=reservation.generation,
            phase="ready", next_step_index=0, task_steps_sha256=hashlib.sha256(b"[]").hexdigest(),
            created_at=utcnow(),
        ))
        with pytest.raises(DBAPIError):
            db.commit()
        db.rollback()
        violations = db.connection().exec_driver_sql("PRAGMA foreign_key_check").all()
        versions = db.scalars(
            select(AgentExecutionCheckpoint.version)
            .where(AgentExecutionCheckpoint.execution_id == cursor.execution_id)
        ).all()
        assert violations == []
        assert versions == [cursor.version]


def test_ready_checkpoint_recovers_same_execution_before_first_dispatch(job_db) -> None:
    task = _agent_task(job_db)
    job_id, old_token, old_reservation, old_fence = _running_agent_claim(job_db, task, lease_seconds=20)
    definition = get_agent_registry().resolve("orbit.generalist", 1)
    first = start_or_resume_background_execution(
        job_db, task_id=task.id, owner_id="owner", reservation=old_reservation, fence=old_fence,
        agent_id=definition.agent_id, registry_version=definition.version,
        definition_fingerprint=definition_fingerprint(definition), privacy_ceiling="local_only",
    )
    now = utcnow()
    with job_db() as db:
        db.execute(update(BackgroundJob).where(BackgroundJob.id == job_id).values(
            lease_expires_at=now - timedelta(seconds=1),
        ))
        db.execute(update(AgentTask).where(AgentTask.id == task.id).values(
            execution_lease_expires_at=now - timedelta(seconds=1),
        ))
        db.commit()
    worker = JobWorker(job_db, lease_seconds=20, jitter=lambda _maximum: 0)
    assert worker.recover_expired_leases(now=now) == 1
    with job_db() as db:
        job = db.get(BackgroundJob, job_id)
        assert job is not None and job.state == "retry_wait"
        job.next_retry_at = now - timedelta(seconds=1)
        db.commit()
    claim = worker._claim_one()
    assert claim is not None and claim[0] == job_id and claim[1] != old_token
    _, token, generation, owner = claim
    with job_db() as db:
        job = db.get(BackgroundJob, job_id)
        assert job is not None and job.lease_expires_at is not None
        reservation = reserve_agent_task(
            db, task.id, owner, lease_seconds=20, lease_expires_at=job.lease_expires_at,
        )
        assert reservation is not None
    fence = JobLeaseFence(
        job_db, job_id=job_id, owner_id=owner, worker_token=token, generation=generation, lease_seconds=20,
    )
    fence.bind_task_reservation(reservation)
    resumed = start_or_resume_background_execution(
        job_db, task_id=task.id, owner_id=owner, reservation=reservation, fence=fence,
        agent_id=definition.agent_id, registry_version=definition.version,
        definition_fingerprint=definition_fingerprint(definition), privacy_ceiling="local_only",
    )
    assert resumed.execution_id == first.execution_id
    assert resumed.next_step_index == 0


def test_emergency_stop_cancels_job_before_checkpoint_recovery(job_db) -> None:
    task = _agent_task(job_db)
    job_id, _, _, _ = _running_agent_claim(job_db, task, lease_seconds=20)
    with job_db() as db:
        trigger_emergency_stop(db, reason="checkpoint recovery stop test")
    worker = JobWorker(job_db)
    assert worker.recover_expired_leases() == 0
    with job_db() as db:
        job = db.get(BackgroundJob, job_id)
        current_task = db.get(AgentTask, task.id)
        assert job is not None and job.state == "cancelled"
        assert current_task is not None and current_task.status == "cancelled"


def test_owner_cancellation_wins_expired_checkpoint_recovery(job_db) -> None:
    task = _agent_task(job_db)
    job_id, _, _, _ = _running_agent_claim(job_db, task, lease_seconds=20)
    now = utcnow()
    with job_db() as db:
        db.execute(
            update(BackgroundJob).where(BackgroundJob.id == job_id).values(
                lease_expires_at=now - timedelta(seconds=2), cancellation_requested_at=now - timedelta(seconds=3)
            )
        )
        db.execute(
            update(AgentTask).where(AgentTask.id == task.id).values(
                execution_lease_expires_at=now - timedelta(seconds=2)
            )
        )
        db.commit()
    assert JobWorker(job_db).recover_expired_leases(now=now) == 1
    with job_db() as db:
        job = db.get(BackgroundJob, job_id)
        current_task = db.get(AgentTask, task.id)
        assert job is not None and job.state == "cancelled"
        assert current_task is not None and current_task.status == "cancelled"


def test_agent_task_reservation_round_trips_utc_and_rejects_expired_owner(job_db) -> None:
    task = _agent_task(job_db)
    with job_db() as db:
        reservation = reserve_agent_task(db, task.id, "owner", lease_seconds=10)
        assert reservation is not None
        row = db.get(AgentTask, task.id, populate_existing=True)
        assert row is not None and row.execution_lease_expires_at is not None
        assert row.execution_lease_expires_at.tzinfo == timezone.utc
        raw_value = db.connection().exec_driver_sql(
            "SELECT execution_lease_expires_at FROM agent_tasks WHERE id = ?", (task.id,)
        ).scalar_one()
        # SQLite stores this as a timezone-less UTC wall clock; the mapped boundary
        # restores UTC awareness when SQLAlchemy materializes the value.
        assert isinstance(raw_value, str) and "+00:00" not in raw_value
        reservation.assert_owned(db)
        row = db.get(AgentTask, task.id, populate_existing=True)
        assert row is not None and row.execution_lease_expires_at is not None
        row.execution_lease_expires_at = utcnow() - timedelta(seconds=1)
        db.commit()

    with job_db() as db:
        with pytest.raises(ExecutionFenceLost, match="no longer current"):
            reservation.assert_owned(db)
        # An expired running task has an uncertain outcome and is never silently reclaimed.
        assert reserve_agent_task(db, task.id, "owner") is None


def test_stale_task_reservation_cannot_assert_or_release_new_owner(job_db) -> None:
    task = _agent_task(job_db)
    with job_db() as db:
        old = reserve_agent_task(db, task.id, "owner")
        assert old is not None
        row = db.get(AgentTask, task.id, populate_existing=True)
        assert row is not None
        row.status = "planned"  # Explicit test-only recovery, not automatic expiry recovery.
        row.execution_lease_expires_at = utcnow() - timedelta(seconds=1)
        db.commit()
    with job_db() as db:
        current = reserve_agent_task(db, task.id, "owner")
        assert current is not None and current.generation == old.generation + 1
    with job_db() as db:
        with pytest.raises(ExecutionFenceLost, match="no longer current"):
            old.assert_owned(db)
        assert release_agent_task(db, old) is False
        row = db.get(AgentTask, task.id, populate_existing=True)
        assert row is not None and row.execution_token == current.token
        assert row.execution_generation == current.generation


def _green_time_task(factory) -> str:
    with factory() as db:
        task = AgentTask(
            definition_fingerprint=definition_fingerprint(get_agent_registry().resolve("orbit.generalist", 1)),
            objective="Read the local clock",
            status="planned",
            steps_json=json.dumps([
                {
                    "id": 1,
                    "title": "Read the local clock",
                    "tool": "get_time",
                    "arguments": {},
                    "status": "pending",
                }
            ]),
        )
        db.add(task)
        db.commit()
        return task.id


def test_real_synchronous_agent_task_reservation_dispatch_and_release(job_db, monkeypatch) -> None:
    task_id = _green_time_task(job_db)
    dispatches: list[str] = []
    monkeypatch.setattr(
        ToolRegistry,
        "_dispatch",
        lambda _registry, name, _arguments: dispatches.append(name) or {"time": "mocked local time"},
    )

    with job_db() as db:
        result = AgentOrchestrator(db, get_router()).execute(task_id, owner_id="owner")
        assert result is not None
        assert result.status == "completed"
        assert json.loads(result.steps_json)[0]["status"] == "completed"
        assert result.execution_owner_id is None
        assert result.execution_token is None
        assert result.execution_lease_expires_at is None

    assert dispatches == ["get_time"]


def test_real_background_agent_task_completes_with_closed_db_connection_at_dispatch(job_db, monkeypatch) -> None:
    task_id = _green_time_task(job_db)
    dispatch_observations: list[tuple[str, int]] = []
    engine = job_db.kw["bind"]

    def dispatch(_registry, name, _arguments):
        dispatch_observations.append((name, engine.pool.checkedout()))
        return {"time": "mocked local time"}

    monkeypatch.setattr(ToolRegistry, "_dispatch", dispatch)
    with job_db() as db:
        job = JobService(db).create_agent_execution(
            owner_id="owner",
            task_id=task_id,
            approval_ids=[],
            idempotency_key="real-worker-task-0001",
        )
        job_id = job.id

    worker = JobWorker(job_db)
    assert asyncio.run(worker.process_once()) is True

    with job_db() as db:
        job = db.get(BackgroundJob, job_id)
        task = db.get(AgentTask, task_id)
        assert job is not None and job.state == "succeeded"
        assert task is not None and task.status == "completed"
        assert task.last_execution_id is not None
        execution = db.get(AgentExecution, task.last_execution_id)
        assert execution is not None and execution.status == "succeeded"
        checkpoints = db.scalars(
            select(AgentExecutionCheckpoint)
            .where(AgentExecutionCheckpoint.execution_id == execution.id)
            .order_by(AgentExecutionCheckpoint.version)
        ).all()
        assert [item.phase for item in checkpoints] == ["ready", "dispatching", "step_completed", "terminal"]
        assert execution.checkpoint_version == checkpoints[-1].version
        assert task.execution_owner_id is None
        assert task.execution_token is None
        assert task.execution_lease_expires_at is None
    assert dispatch_observations == [("get_time", 0)]


def test_synchronous_and_background_paths_share_task_reservation(job_db) -> None:
    task = _agent_task(job_db)
    with job_db() as db:
        reservation = reserve_agent_task(db, task.id, "owner")
        assert reservation is not None
    with job_db() as db:
        assert reserve_agent_task(db, task.id, "owner") is None
    with job_db() as db:
        row = db.get(AgentTask, task.id)
        assert row is not None and row.execution_token == reservation.token


def test_old_fencing_generation_cannot_complete_new_lease(job_db) -> None:
    job_id = _job(job_db, retry_safe=True)
    old_worker = JobWorker(job_db, jitter=lambda _maximum: 0)
    old_claim = old_worker._claim_one()
    assert old_claim is not None
    old_token, old_generation = old_claim[1], old_claim[2]
    with job_db() as db:
        row = db.get(BackgroundJob, job_id)
        assert row is not None
        row.lease_expires_at = utcnow() - timedelta(seconds=1)
        db.commit()
    assert old_worker.recover_expired_leases() == 1
    with job_db() as db:
        row = db.get(BackgroundJob, job_id)
        assert row is not None
        row.next_retry_at = utcnow() - timedelta(seconds=1)
        db.commit()
    new_claim = JobWorker(job_db)._claim_one()
    assert new_claim is not None and new_claim[2] == old_generation + 1
    with job_db() as db:
        changed = db.execute(
            update(BackgroundJob)
            .where(
                BackgroundJob.id == job_id,
                BackgroundJob.state == "running",
                BackgroundJob.worker_token == old_token,
                BackgroundJob.ownership_generation == old_generation,
            )
            .values(state="succeeded")
        )
        db.commit()
        row = db.get(BackgroundJob, job_id)
        assert changed.rowcount == 0
        assert row is not None and row.ownership_generation == old_generation + 1 and row.state == "running"


def test_expired_lease_fails_closed_for_uncertain_side_effect(job_db) -> None:
    job_id = _job(job_db)
    worker = JobWorker(job_db, lease_seconds=10)
    claim = worker._claim_one()
    assert claim is not None
    with job_db() as db:
        job = db.get(BackgroundJob, job_id)
        assert job is not None
        job.lease_expires_at = utcnow() - timedelta(seconds=1)
        db.commit()
    assert worker.recover_expired_leases() == 1
    with job_db() as db:
        job = db.get(BackgroundJob, job_id)
        assert job is not None
        assert job.state == "failed"
        assert job.error_classification == "lease_expired_unknown_outcome"
        assert "not replayed" in job.error_summary


def test_stale_worker_fence_blocks_dispatch_after_lease_recovery(job_db) -> None:
    job_id = _job(job_db)
    started = threading.Event()
    release = threading.Event()
    side_effects: list[str] = []

    def fenced_handler(_payload, _factory, fence):
        started.set()
        release.wait(timeout=3)
        fence.assert_owned()
        side_effects.append("dispatch")

    worker = JobWorker(job_db, handlers={"test_job": fenced_handler})

    async def run_probe() -> None:
        processing = asyncio.create_task(worker.process_once())
        assert await asyncio.to_thread(started.wait, 2)
        with job_db() as db:
            row = db.get(BackgroundJob, job_id)
            assert row is not None
            row.lease_expires_at = utcnow() - timedelta(seconds=1)
            db.commit()
        assert await asyncio.to_thread(worker.recover_expired_leases) == 1
        release.set()
        await processing

    asyncio.run(run_probe())
    assert side_effects == []
    with job_db() as db:
        row = db.get(BackgroundJob, job_id)
        assert row is not None and row.state == "failed"


def test_tool_registry_checks_fence_immediately_before_dispatch(job_db, monkeypatch) -> None:
    calls: list[str] = []
    fence_calls = 0
    with job_db() as db:
        registry = ToolRegistry(db)
        monkeypatch.setattr(registry, "_dispatch", lambda name, _args: calls.append(name) or {})

        def lost() -> None:
            nonlocal fence_calls
            fence_calls += 1
            if fence_calls == 2:
                raise ExecutionFenceLost("expired after authorization")

        result = registry.execute("get_time", {}, execution_fence=lost)
        assert result.execution_status == "blocked"
    assert fence_calls == 2
    assert calls == []


def test_safe_retry_uses_exponential_backoff_and_attempt_cap(job_db) -> None:
    job_id = _job(job_db, retry_safe=True, max_attempts=2)

    def fail_retryably(_payload, _factory, _fence):
        raise JobExecutionError("temporary", "Temporary test failure.", retryable=True)

    worker = JobWorker(job_db, handlers={"test_job": fail_retryably}, jitter=lambda _maximum: 0)
    asyncio.run(worker.process_once())
    with job_db() as db:
        job = db.get(BackgroundJob, job_id)
        assert job is not None
        assert job.state == "retry_wait"
        assert job.attempt_count == 1
        assert job.next_retry_at is not None
        job.next_retry_at = utcnow() - timedelta(seconds=1)
        db.commit()
    asyncio.run(worker.process_once())
    with job_db() as db:
        job = db.get(BackgroundJob, job_id)
        assert job is not None
        assert job.state == "failed"
        assert job.attempt_count == 2


def test_owner_isolation_in_job_service(job_db) -> None:
    task = _agent_task(job_db)
    with job_db() as db:
        job = JobService(db).create_agent_execution(
            owner_id="owner", task_id=task.id, approval_ids=[], idempotency_key="owner-scope-key-0001"
        )
        job_id = job.id
    with job_db() as db:
        assert JobService(db).get(job_id, "other-owner") is None
        assert JobService(db).list("other-owner") == []


def test_emergency_stop_cancels_queued_job(job_db) -> None:
    job_id = _job(job_db)
    with job_db() as db:
        _state, _tasks, _approvals, _audit = trigger_emergency_stop(db)
    worker = JobWorker(job_db)
    assert worker._claim_one() is None
    with job_db() as db:
        job = db.get(BackgroundJob, job_id)
        assert job is not None and job.state == "cancelled"


def test_emergency_stop_blocks_new_job_enqueue(job_db) -> None:
    task = _agent_task(job_db)
    with job_db() as db:
        trigger_emergency_stop(db)
    with job_db() as db:
        with pytest.raises(JobConflictError, match="Emergency Stop"):
            JobService(db).create_agent_execution(
                owner_id="owner", task_id=task.id, approval_ids=[], idempotency_key="stop-gate-test-0001"
            )


def test_worker_commits_claim_before_handler_and_drains_on_shutdown(job_db) -> None:
    _job(job_db)
    observed: list[str] = []

    def inspect_running(_payload, factory, _fence):
        engine = factory.kw["bind"]
        assert engine.pool.checkedout() == 0
        with factory() as db:
            row = db.scalar(select(BackgroundJob).where(BackgroundJob.state == "running"))
            assert row is not None
            observed.append(row.state)
        time.sleep(0.03)

    async def run_worker() -> None:
        worker = JobWorker(job_db, handlers={"test_job": inspect_running}, poll_seconds=0.1)
        await worker.start()
        await asyncio.sleep(0.02)
        await worker.stop(timeout=1.0)

    asyncio.run(run_worker())
    assert observed == ["running"]
    with job_db() as db:
        job = db.scalar(select(BackgroundJob))
        assert job is not None and job.state == "succeeded"


def test_job_read_session_is_closed_during_long_running_handler(job_db) -> None:
    engine = job_db.kw["bind"]
    created_sessions: list["ObservedSession"] = []
    started = threading.Event()
    release = threading.Event()

    class ObservedSession(Session):
        def __init__(self, *args, **kwargs):
            super().__init__(*args, **kwargs)
            self.was_closed = False
            created_sessions.append(self)

        def close(self) -> None:
            self.was_closed = True
            super().close()

    tracked_factory = sessionmaker(
        bind=engine,
        class_=ObservedSession,
        autoflush=False,
        autocommit=False,
        expire_on_commit=False,
    )
    _job(tracked_factory)

    def blocked_handler(_payload, _factory, _fence):
        assert created_sessions and all(session.was_closed for session in created_sessions)
        assert engine.pool.checkedout() == 0
        started.set()
        assert release.wait(timeout=3)
        assert all(session.was_closed for session in created_sessions)
        assert engine.pool.checkedout() == 0

    worker = JobWorker(tracked_factory, handlers={"test_job": blocked_handler})

    async def run_probe() -> None:
        processing = asyncio.create_task(worker.process_once())
        assert await asyncio.to_thread(started.wait, 2)
        assert engine.pool.checkedout() == 0
        assert all(session.was_closed for session in created_sessions)
        release.set()
        await processing

    asyncio.run(run_probe())


def test_real_heartbeat_database_failure_fences_running_handler(monkeypatch, job_db) -> None:
    job_id = _job(job_db)
    handler_started = threading.Event()
    heartbeat_failed = threading.Event()
    release_handler = threading.Event()
    side_effects: list[str] = []
    original_heartbeat = JobLeaseFence.heartbeat

    class UnavailableSessionFactory:
        def __call__(self):
            raise OperationalError("heartbeat probe", {}, RuntimeError("database unavailable"))

    def heartbeat_with_database_failure(fence):
        if handler_started.is_set() and not heartbeat_failed.is_set():
            fence.session_factory = UnavailableSessionFactory()
            result = original_heartbeat(fence)
            heartbeat_failed.set()
            return result
        return original_heartbeat(fence)

    monkeypatch.setattr(JobLeaseFence, "heartbeat", heartbeat_with_database_failure)

    def handler(_payload, _factory, fence):
        handler_started.set()
        assert release_handler.wait(timeout=6)
        fence.assert_owned()
        side_effects.append("dispatch")

    worker = JobWorker(job_db, lease_seconds=10, handlers={"test_job": handler})

    async def run_probe() -> None:
        processing = asyncio.create_task(worker.process_once())
        assert await asyncio.to_thread(handler_started.wait, 2)
        assert await asyncio.to_thread(heartbeat_failed.wait, 5)
        release_handler.set()
        await processing

    asyncio.run(run_probe())
    assert side_effects == []
    assert worker.health_state == "degraded"
    with job_db() as db:
        row = db.get(BackgroundJob, job_id)
        assert row is not None and row.state == "failed"
        assert row.error_classification == "execution_fence_lost"


def test_heartbeat_loss_blocks_handler_and_worker_recovers(monkeypatch, job_db) -> None:
    job_id = _job(job_db)
    started = threading.Event()
    release = threading.Event()
    lost = threading.Event()
    side_effects: list[str] = []

    def handler(_payload, _factory, fence):
        started.set()
        release.wait(timeout=3)
        fence.assert_owned()
        side_effects.append("dispatch")

    worker = JobWorker(job_db, handlers={"test_job": handler})

    async def injected_heartbeat(fence):
        await asyncio.to_thread(started.wait, 2)
        fence.mark_lost("injected_database_failure")
        worker._degraded("injected_database_failure")
        lost.set()

    monkeypatch.setattr(worker, "_heartbeat", injected_heartbeat)

    async def run_probe() -> None:
        processing = asyncio.create_task(worker.process_once())
        assert await asyncio.to_thread(started.wait, 2)
        assert await asyncio.to_thread(lost.wait, 2)
        release.set()
        await processing

    asyncio.run(run_probe())
    assert side_effects == []
    assert worker.health_state == "degraded"
    with job_db() as db:
        row = db.get(BackgroundJob, job_id)
        assert row is not None and row.state == "failed"
        assert row.error_classification == "execution_fence_lost"


def test_worker_survives_transient_poll_database_error(job_db, monkeypatch) -> None:
    worker = JobWorker(job_db, poll_seconds=0.1)
    attempts = 0

    degraded = threading.Event()
    original_degraded = worker._degraded

    def record_degraded(error):
        original_degraded(error)
        degraded.set()

    monkeypatch.setattr(worker, "_degraded", record_degraded)

    def flaky_claim():
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            raise OperationalError("job poll probe", {}, RuntimeError("simulated transient database error"))
        return None

    monkeypatch.setattr(worker, "_claim_one", flaky_claim)

    async def run_probe() -> None:
        await worker.start()
        assert await asyncio.to_thread(degraded.wait, 1)
        assert worker.health_snapshot()["state"] == "degraded"
        deadline = asyncio.get_running_loop().time() + 2
        while worker.health_snapshot()["state"] != "healthy" and asyncio.get_running_loop().time() < deadline:
            await asyncio.sleep(0.02)
        assert attempts >= 2
        assert worker.health_snapshot()["state"] == "healthy"
        await worker.stop(timeout=1)

    asyncio.run(run_probe())
    assert worker.health_state == "stopped"
    assert worker.last_error == ""


def test_agent_job_does_not_bypass_sensitive_approval(job_db) -> None:
    with job_db() as db:
        task = AgentTask(
            definition_fingerprint=definition_fingerprint(get_agent_registry().resolve("orbit.generalist", 1)),
            objective="Open notepad",
            status="awaiting_approval",
            requires_approval=True,
            steps_json=json.dumps([
                {
                    "id": 1,
                    "title": "Launch Notepad",
                    "tool": "launch_app",
                    "arguments": {"app_name": "notepad"},
                    "requires_approval": True,
                    "status": "pending",
                }
            ]),
        )
        db.add(task)
        db.commit()
        task_id = task.id
    with job_db() as db:
        job = JobService(db).create_agent_execution(
            owner_id="owner", task_id=task_id, approval_ids=[], idempotency_key="approval-job-test-0001"
        )
        job_id = job.id
    worker = JobWorker(job_db)
    asyncio.run(worker.process_once())
    with job_db() as db:
        job = db.get(BackgroundJob, job_id)
        task = db.get(AgentTask, task_id)
        assert job is not None and job.state == "failed"
        assert task is not None and task.status == "awaiting_approval"


def test_job_events_are_append_only(job_db) -> None:
    task = _agent_task(job_db)
    with job_db() as db:
        job = JobService(db).create_agent_execution(
            owner_id="owner", task_id=task.id, approval_ids=[], idempotency_key="audit-event-key-0001"
        )
        event = db.scalar(select(BackgroundJobEvent).where(BackgroundJobEvent.job_id == job.id))
        assert event is not None
        event.detail = "tampered"
        with pytest.raises(Exception):
            db.commit()
        db.rollback()


def test_init_db_adds_job_tables_without_rewriting_existing_agent_rows(tmp_path: Path) -> None:
    database_path = tmp_path / "legacy.db"
    engine = create_db_engine(f"sqlite:///{database_path}")
    with engine.begin() as connection:
        connection.exec_driver_sql(
            "CREATE TABLE agent_tasks (id VARCHAR(36) PRIMARY KEY, objective TEXT NOT NULL, "
            "status VARCHAR(30) NOT NULL, steps_json TEXT NOT NULL, result_summary TEXT NOT NULL, "
            "requires_approval BOOLEAN NOT NULL, created_at DATETIME NOT NULL, updated_at DATETIME NOT NULL)"
        )
        connection.exec_driver_sql(
            "INSERT INTO agent_tasks VALUES "
            "('legacy-task-id', 'old task', 'planned', '[]', '', 0, CURRENT_TIMESTAMP, CURRENT_TIMESTAMP)"
        )
    init_db(engine)
    with engine.connect() as connection:
        existing = connection.execute(text("SELECT objective FROM agent_tasks WHERE id='legacy-task-id'")).scalar_one()
        new_tables = connection.exec_driver_sql("SELECT name FROM sqlite_master WHERE type='table'").scalars().all()
    engine.dispose()
    assert existing == "old task"
    assert {"background_jobs", "background_job_events"}.issubset(set(new_tables))


def test_init_db_adds_task_reservation_and_approval_binding_columns(tmp_path: Path) -> None:
    database_path = tmp_path / "legacy_security.db"
    engine = create_db_engine(f"sqlite:///{database_path}")
    with engine.begin() as connection:
        connection.exec_driver_sql(
            "CREATE TABLE agent_tasks (id VARCHAR(36) PRIMARY KEY, objective TEXT NOT NULL, "
            "status VARCHAR(30) NOT NULL, steps_json TEXT NOT NULL, result_summary TEXT NOT NULL, "
            "requires_approval BOOLEAN NOT NULL, created_at DATETIME NOT NULL, updated_at DATETIME NOT NULL)"
        )
        connection.exec_driver_sql(
            "CREATE TABLE approval_requests (id VARCHAR(36) PRIMARY KEY, action_type VARCHAR(100) NOT NULL, "
            "zone VARCHAR(20) NOT NULL, resource_summary VARCHAR(300) NOT NULL, payload_json TEXT NOT NULL, "
            "action_hash VARCHAR(64) NOT NULL, status VARCHAR(30) NOT NULL, requested_by VARCHAR(120) NOT NULL, "
            "decision_note TEXT NOT NULL, created_at DATETIME NOT NULL, decided_at DATETIME, consumed_at DATETIME, expires_at DATETIME NOT NULL)"
        )
        connection.exec_driver_sql(
            "INSERT INTO approval_requests VALUES "
            "('legacy-approval', 'launch_app', 'yellow', 'tool:launch_app', '{\"app_name\":\"notepad\"}', "
            "'legacy-hash', 'approved', 'owner', '', CURRENT_TIMESTAMP, CURRENT_TIMESTAMP, NULL, CURRENT_TIMESTAMP)"
        )
    init_db(engine)
    with engine.connect() as connection:
        task_columns = {row[1] for row in connection.exec_driver_sql("PRAGMA table_info(agent_tasks)").all()}
        approval_columns = {row[1] for row in connection.exec_driver_sql("PRAGMA table_info(approval_requests)").all()}
        owner = connection.exec_driver_sql(
            "SELECT owner_id FROM approval_requests WHERE id='legacy-approval'"
        ).scalar_one()
    engine.dispose()
    assert {"execution_owner_id", "execution_token", "execution_generation", "execution_lease_expires_at"} <= task_columns
    assert {"owner_id", "agent_task_id", "agent_step_id"} <= approval_columns
    assert owner == "owner"


def test_init_db_adds_cancellation_timestamp_to_existing_job_table(tmp_path: Path) -> None:
    engine = create_db_engine(f"sqlite:///{tmp_path / 'pre_cancel_jobs.db'}")
    init_db(engine)
    with engine.begin() as connection:
        connection.exec_driver_sql("ALTER TABLE background_jobs DROP COLUMN cancellation_requested_at")
        assert "cancellation_requested_at" not in {
            row[1] for row in connection.exec_driver_sql("PRAGMA table_info(background_jobs)").all()
        }
    init_db(engine)
    with engine.connect() as connection:
        columns = {row[1] for row in connection.exec_driver_sql("PRAGMA table_info(background_jobs)").all()}
    engine.dispose()
    assert "cancellation_requested_at" in columns


def test_recovery_processes_250_expired_jobs_in_bounded_batches(job_db) -> None:
    now = utcnow()
    ids = [_job(job_db, retry_safe=False) for _ in range(250)]
    with job_db() as db:
        db.execute(
            update(BackgroundJob)
            .where(BackgroundJob.id.in_(ids))
            .values(
                state="running", worker_token="crashed-worker",
                ownership_generation=1, lease_expires_at=now - timedelta(seconds=2),
                attempt_count=1,
            )
        )
        db.commit()
    worker = JobWorker(job_db, recovery_batch_size=37)
    assert worker.recover_expired_leases(now=now) == 250
    health = worker.health_snapshot()
    assert health["recovery_pending"] is False
    assert health["last_recovery_count"] == 250
    assert health["last_recovery_batches"] == 7
    with job_db() as db:
        assert db.scalar(select(func.count()).select_from(BackgroundJob).where(BackgroundJob.id.in_(ids), BackgroundJob.state == "failed")) == 250


def test_concurrent_recovery_is_compare_and_swap_safe_before_claim(job_db) -> None:
    now = utcnow()
    ids = [_job(job_db, retry_safe=True) for _ in range(24)]
    with job_db() as db:
        db.execute(
            update(BackgroundJob).where(BackgroundJob.id.in_(ids)).values(
                state="running", worker_token="interrupted", ownership_generation=3,
                attempt_count=0, lease_expires_at=now - timedelta(seconds=1),
            )
        )
        db.commit()
    workers = [JobWorker(job_db, recovery_batch_size=5, jitter=lambda _maximum: 0) for _ in range(2)]
    with ThreadPoolExecutor(max_workers=2) as pool:
        recovered = list(pool.map(lambda worker: worker.recover_expired_leases(now=now), workers))
    assert sum(recovered) == 24
    with job_db() as db:
        db.execute(
            update(BackgroundJob).where(BackgroundJob.id.in_(ids)).values(next_retry_at=utcnow() - timedelta(seconds=1))
        )
        db.commit()
    claimers = [JobWorker(job_db) for _ in range(2)]
    with ThreadPoolExecutor(max_workers=2) as pool:
        claims = list(pool.map(lambda worker: worker._claim_one(), claimers))
    winners = [claim for claim in claims if claim is not None]
    assert len(winners) == 2
    assert len({claim[0] for claim in winners}) == 2
    assert all(claim[2] == 4 for claim in winners)


def test_cancel_queued_and_retry_wait_jobs_and_reject_terminal(job_db) -> None:
    queued_id = _job(job_db)
    retry_id = _job(job_db, state="retry_wait", retry_safe=True)
    with job_db() as db:
        queued = JobService(db).cancel(queued_id, "owner")
        retry = JobService(db).cancel(retry_id, "owner")
        assert queued.state == "cancelled" and queued.completed_at is not None
        assert retry.state == "cancelled" and retry.completed_at is not None
        with pytest.raises(JobConflictError, match="terminal"):
            JobService(db).cancel(queued_id, "owner")
    worker = JobWorker(job_db)
    assert asyncio.run(worker.process_once()) is False


def test_queued_job_for_task_awaiting_human_approval_can_be_cancelled(job_db) -> None:
    with job_db() as db:
        task = AgentTask(
            objective="Open Notepad after approval",
            status="awaiting_approval",
            requires_approval=True,
            steps_json=json.dumps([
                {
                    "id": 1, "title": "Launch Notepad", "tool": "launch_app",
                    "arguments": {"app_name": "notepad"}, "requires_approval": True,
                    "status": "pending",
                }
            ]),
        )
        db.add(task)
        db.commit()
        task_id = task.id
    with job_db() as db:
        job = JobService(db).create_agent_execution(
            owner_id="owner", task_id=task_id, approval_ids=[],
            idempotency_key="cancel-approval-wait-queued-01",
        )
        job_id = job.id
        cancelled = JobService(db).cancel(job_id, "owner")
        assert cancelled.state == "cancelled"
        task = db.get(AgentTask, task_id)
        assert task is not None and task.status == "awaiting_approval"


def test_running_job_cancellation_stops_at_cooperative_fence(job_db) -> None:
    job_id = _job(job_db)
    started = threading.Event()
    continue_handler = threading.Event()
    dispatched: list[str] = []

    def handler(_payload, _factory, fence):
        started.set()
        assert continue_handler.wait(timeout=3)
        fence.assert_owned()
        dispatched.append("side_effect")

    worker = JobWorker(job_db, handlers={"test_job": handler})

    async def exercise() -> None:
        processing = asyncio.create_task(worker.process_once())
        assert await asyncio.to_thread(started.wait, 2)
        with job_db() as db:
            requested = JobService(db).cancel(job_id, "owner")
            assert requested.state == "running" and requested.cancellation_requested_at is not None
        continue_handler.set()
        await processing

    asyncio.run(exercise())
    assert dispatched == []
    with job_db() as db:
        row = db.get(BackgroundJob, job_id)
        assert row is not None and row.state == "cancelled"


def test_cancel_request_wins_race_with_stale_worker_completion(job_db) -> None:
    job_id = _job(job_db)
    claim = JobWorker(job_db)._claim_one()
    assert claim is not None
    _, token, generation, owner = claim
    with job_db() as db:
        JobService(db).cancel(job_id, owner)
    stale = JobWorker(job_db)
    stale._finalize_cancel_if_requested(job_id, owner, token, generation)
    with job_db() as db:
        row = db.get(BackgroundJob, job_id)
        assert row is not None and row.state == "cancelled"
        assert row.worker_token is None


def test_execution_timeout_fails_without_retry(job_db) -> None:
    job_id = _job(job_db, retry_safe=True, max_attempts=5)
    dispatched: list[str] = []

    def slow_handler(_payload, _factory, fence):
        time.sleep(1.2)
        fence.assert_owned()
        dispatched.append("late_dispatch")

    worker = JobWorker(
        job_db, lease_seconds=10, execution_timeout_seconds=1,
        handlers={"test_job": slow_handler},
    )
    asyncio.run(worker.process_once())
    assert dispatched == []
    with job_db() as db:
        row = db.get(BackgroundJob, job_id)
        assert row is not None and row.state == "failed"
        assert row.error_classification == "execution_timeout"


def test_shutdown_requests_cooperative_cancellation_for_inflight_job(job_db) -> None:
    job_id = _job(job_db)
    started = threading.Event()
    stopped_at_fence = threading.Event()

    def handler(_payload, _factory, fence):
        started.set()
        deadline = time.monotonic() + 2
        while time.monotonic() < deadline:
            try:
                fence.assert_owned()
            except ExecutionFenceLost:
                stopped_at_fence.set()
                raise
            time.sleep(0.02)

    worker = JobWorker(job_db, handlers={"test_job": handler})

    async def exercise() -> None:
        await worker.start()
        assert await asyncio.to_thread(started.wait, 2)
        await worker.stop(timeout=0.1)

    asyncio.run(exercise())
    assert stopped_at_fence.is_set()
    with job_db() as db:
        row = db.get(BackgroundJob, job_id)
        assert row is not None and row.state == "cancelled"


def test_emergency_stop_wins_against_running_worker_completion(job_db) -> None:
    job_id = _job(job_db)
    started = threading.Event()
    continue_handler = threading.Event()
    worker = JobWorker(job_db, handlers={
        "test_job": lambda _payload, _factory, _fence: (started.set(), continue_handler.wait(timeout=3))
    })

    async def exercise() -> None:
        processing = asyncio.create_task(worker.process_once())
        assert await asyncio.to_thread(started.wait, 2)
        with job_db() as db:
            trigger_emergency_stop(db)
        continue_handler.set()
        await processing

    asyncio.run(exercise())
    with job_db() as db:
        row = db.get(BackgroundJob, job_id)
        assert row is not None and row.state == "cancelled"


def test_agent_orchestrator_cancellation_between_steps_stops_second_dispatch(job_db, monkeypatch) -> None:
    with job_db() as db:
        task = AgentTask(
            definition_fingerprint=definition_fingerprint(get_agent_registry().resolve("orbit.generalist", 1)),
            objective="Read local status twice",
            status="planned",
            steps_json=json.dumps([
                {"id": 1, "title": "Read clock", "tool": "get_time", "arguments": {}, "status": "pending"},
                {"id": 2, "title": "Read clock again", "tool": "get_time", "arguments": {}, "status": "pending"},
            ]),
        )
        db.add(task)
        db.commit()
        task_id = task.id
    with job_db() as db:
        job = JobService(db).create_agent_execution(
            owner_id="owner", task_id=task_id, approval_ids=[], idempotency_key="cancel-between-steps-001"
        )
        job_id = job.id
    calls: list[str] = []

    def dispatch(_registry, name, _arguments):
        calls.append(name)
        with job_db() as cancel_db:
            JobService(cancel_db).cancel(job_id, "owner")
        return {"time": "mocked local time"}

    monkeypatch.setattr(ToolRegistry, "_dispatch", dispatch)
    assert asyncio.run(JobWorker(job_db).process_once()) is True
    assert calls == ["get_time"]
    with job_db() as db:
        job = db.get(BackgroundJob, job_id)
        task = db.get(AgentTask, task_id)
        assert job is not None and job.state == "cancelled"
        assert task is not None and task.status == "cancelled"


def test_cancellation_during_approval_validation_blocks_dispatch(job_db, monkeypatch) -> None:
    step = {"id": 1, "title": "Launch Notepad", "tool": "launch_app",
            "arguments": {"app_name": "notepad"}, "requires_approval": True, "status": "pending"}
    with job_db() as db:
        task = AgentTask(objective="Open Notepad", status="awaiting_approval",
                         requires_approval=True, steps_json=json.dumps([step]),
                         definition_fingerprint=definition_fingerprint(get_agent_registry().resolve("orbit.generalist", 1)))
        db.add(task)
        db.commit()
        task_id = task.id
        approval = create_approval_request(
            db, "launch_app", "tool:launch_app", step["arguments"], owner_id="owner",
            agent_task_id=task_id, agent_step_id=1,
        )
        decide_approval(db, approval.id, True)
        approval_id = approval.id
    with job_db() as db:
        job = JobService(db).create_agent_execution(
            owner_id="owner", task_id=task_id, approval_ids=[approval_id],
            idempotency_key="cancel-approval-check-001",
        )
        job_id = job.id
    authorization_entered = threading.Event()
    resume_authorization = threading.Event()
    dispatched: list[str] = []
    original_authorize = SecurityAuthority.authorize

    def delayed_authorize(authority, action_type, *args, **kwargs):
        if action_type == "launch_app":
            authorization_entered.set()
            assert resume_authorization.wait(timeout=3)
        return original_authorize(authority, action_type, *args, **kwargs)

    monkeypatch.setattr(SecurityAuthority, "authorize", delayed_authorize)
    monkeypatch.setattr(ToolRegistry, "_dispatch", lambda _registry, name, _args: dispatched.append(name) or {})
    worker = JobWorker(job_db)

    async def exercise() -> None:
        processing = asyncio.create_task(worker.process_once())
        assert await asyncio.to_thread(authorization_entered.wait, 2)
        with job_db() as db:
            JobService(db).cancel(job_id, "owner")
        resume_authorization.set()
        await processing

    asyncio.run(exercise())
    assert dispatched == []
    with job_db() as db:
        job = db.get(BackgroundJob, job_id)
        assert job is not None and job.state == "cancelled"


def test_real_finalization_database_failure_recovers_without_restart(tmp_path: Path) -> None:
    engine = create_db_engine(f"sqlite:///{tmp_path / 'finalization_recovery.db'}")
    init_db(engine)
    handler_finished = threading.Event()
    injected = {"failed": False}

    class FailFinalizationOnceSession(Session):
        def execute(self, statement, params=None, *args, **kwargs):
            sql = str(statement).upper()
            if handler_finished.is_set() and not injected["failed"] and "UPDATE BACKGROUND_JOBS SET STATE" in sql:
                injected["failed"] = True
                raise OperationalError("finalization failure probe", {}, RuntimeError("transient database error"))
            return super().execute(statement, params, *args, **kwargs)

    factory = sessionmaker(
        bind=engine, class_=FailFinalizationOnceSession,
        autoflush=False, autocommit=False, expire_on_commit=False,
    )
    with factory() as db:
        job = BackgroundJob(
            owner_id="owner", job_type="test_job", resource_key="", input_json="{}",
            state="queued", attempt_count=0, max_attempts=2, retry_safe=False,
            idempotency_key="finalization-recovery-0001",
        )
        db.add(job)
        db.commit()
        job_id = job.id

    def handler(_payload, _factory, _fence):
        handler_finished.set()

    worker = JobWorker(factory, poll_seconds=0.1, lease_seconds=10, handlers={"test_job": handler})

    async def run_until_recovered() -> None:
        await worker.start()
        deadline = asyncio.get_running_loop().time() + 20
        while asyncio.get_running_loop().time() < deadline:
            with factory() as db:
                current = db.get(BackgroundJob, job_id)
                if current is not None and current.state == "failed" and current.error_classification == "lease_expired_unknown_outcome":
                    break
            await asyncio.sleep(0.1)
        else:
            raise AssertionError("The worker did not recover the expired job without restart.")
        await worker.stop(timeout=1)

    try:
        asyncio.run(run_until_recovered())
        assert injected["failed"] is True
        health = worker.health_snapshot()
        assert health["last_recovery_count"] == 1
        assert health["recovery_pending"] is False
    finally:
        engine.dispose()


def test_worker_task_reservation_uses_and_obeys_shorter_job_lease(job_db, monkeypatch) -> None:
    task_id = _green_time_task(job_db)
    with job_db() as db:
        job = JobService(db).create_agent_execution(
            owner_id="owner", task_id=task_id, approval_ids=[], idempotency_key="short-job-lease-task-001"
        )
        job_id = job.id
    observed_lease_seconds: list[int] = []
    observed_raw_leases: list[tuple[str, str]] = []
    from app.agents import orchestrator as orchestrator_module

    original_reserve = orchestrator_module.reserve_agent_task

    def capture_reservation(*args, **kwargs):
        observed_lease_seconds.append(kwargs["lease_seconds"])
        return original_reserve(*args, **kwargs)

    def inspect_before_dispatch(registry, _name, _arguments):
        with job_db() as db:
            task_expiry = db.connection().exec_driver_sql(
                "SELECT execution_lease_expires_at FROM agent_tasks WHERE id = ?", (task_id,)
            ).scalar_one()
            job_expiry = db.connection().exec_driver_sql(
                "SELECT lease_expires_at FROM background_jobs WHERE id = ?", (job_id,)
            ).scalar_one()
        observed_raw_leases.append((task_expiry, job_expiry))
        return {"time": "mocked local time"}

    monkeypatch.setattr(orchestrator_module, "reserve_agent_task", capture_reservation)
    monkeypatch.setattr(ToolRegistry, "_dispatch", inspect_before_dispatch)
    assert asyncio.run(JobWorker(job_db, lease_seconds=10).process_once()) is True
    assert observed_lease_seconds == [10]
    assert len(observed_raw_leases) == 1
    assert observed_raw_leases[0][0] <= observed_raw_leases[0][1]


def test_expired_job_reconciles_only_expired_task_reservation_and_stale_release_fails(job_db) -> None:
    now = utcnow()
    with job_db() as db:
        task = AgentTask(
            objective="abandoned reservation", status="running", steps_json="[]",
            execution_owner_id="owner", execution_token="old-task-token", execution_generation=7,
            execution_lease_expires_at=now + timedelta(seconds=20),
        )
        db.add(task)
        db.flush()
        job = BackgroundJob(
            owner_id="owner", job_type="agent_task_execution", resource_key=task.id, input_json="{}",
            state="running", attempt_count=1, max_attempts=2, retry_safe=False,
            idempotency_key="orphan-reservation-probe", worker_token="old-job-token",
            ownership_generation=4, lease_expires_at=now - timedelta(seconds=1),
        )
        db.add(job)
        db.commit()
        task_id = task.id
        job_id = job.id
    worker = JobWorker(job_db, recovery_batch_size=5)
    assert worker.recover_expired_leases(now=now) == 1
    with job_db() as db:
        task = db.get(AgentTask, task_id)
        assert task is not None and task.status == "running"
        assert task.execution_token == "old-task-token"
        task.execution_lease_expires_at = now - timedelta(seconds=1)
        db.commit()
    assert worker.recover_expired_leases(now=now) == 0
    assert worker.health_snapshot()["last_reconciled_task_count"] == 1
    stale = AgentTaskReservation(
        task_id=task_id, owner_id="owner", token="old-task-token", generation=7, lease_seconds=120,
    )
    with job_db() as db:
        task = db.get(AgentTask, task_id)
        job = db.get(BackgroundJob, job_id)
        assert task is not None and task.status == "failed" and task.execution_token is None
        assert job is not None and job.state == "failed"
        assert release_agent_task(db, stale) is False
        fresh_task = AgentTask(objective="fresh task after review", status="planned", steps_json="[]")
        db.add(fresh_task)
        db.commit()
        fresh_id = fresh_task.id
    with job_db() as db:
        assert reserve_agent_task(db, fresh_id, "owner", lease_seconds=10) is not None


def test_reservation_expiry_during_agent_execution_blocks_next_dispatch(job_db, monkeypatch) -> None:
    with job_db() as db:
        task = AgentTask(
                definition_fingerprint=definition_fingerprint(get_agent_registry().resolve("orbit.generalist", 1)),
            objective="Two local reads",
            status="planned",
            steps_json=json.dumps([
                {"id": 1, "title": "First read", "tool": "get_time", "arguments": {}, "status": "pending"},
                {"id": 2, "title": "Second read", "tool": "get_time", "arguments": {}, "status": "pending"},
            ]),
        )
        db.add(task)
        db.commit()
        task_id = task.id
    with job_db() as db:
        job = JobService(db).create_agent_execution(
            owner_id="owner", task_id=task_id, approval_ids=[], idempotency_key="reservation-expires-in-step"
        )
        job_id = job.id
    dispatched: list[str] = []

    def expire_reservation(registry, name, _arguments):
        dispatched.append(name)
        with job_db() as db:
            db.execute(
                update(AgentTask)
                .where(AgentTask.id == task_id)
                .values(execution_lease_expires_at=utcnow() - timedelta(seconds=1))
            )
            db.commit()
        return {"time": "mocked local time"}

    monkeypatch.setattr(ToolRegistry, "_dispatch", expire_reservation)
    assert asyncio.run(JobWorker(job_db, lease_seconds=10).process_once()) is True
    assert dispatched == ["get_time"]
    with job_db() as db:
        job = db.get(BackgroundJob, job_id)
        task = db.get(AgentTask, task_id)
        assert job is not None and job.state == "failed"
        assert task is not None and task.status == "failed"
        assert task.execution_token is None


def test_worker_crash_with_both_leases_expired_fails_closed_and_reconciles_task(job_db) -> None:
    now = utcnow()
    with job_db() as db:
        task = AgentTask(
            objective="crashed task", status="running", steps_json="[]",
            execution_owner_id="owner", execution_token="crashed-task-token", execution_generation=2,
            execution_lease_expires_at=now - timedelta(seconds=2),
        )
        db.add(task)
        db.flush()
        job = BackgroundJob(
            owner_id="owner", job_type="agent_task_execution", resource_key=task.id, input_json="{}",
            state="running", attempt_count=1, max_attempts=3, retry_safe=False,
            idempotency_key="crash-both-leases-expired", worker_token="crashed-job-token",
            ownership_generation=5, lease_expires_at=now - timedelta(seconds=1),
        )
        db.add(job)
        db.commit()
        task_id, job_id = task.id, job.id
    worker = JobWorker(job_db, lease_seconds=10)
    assert worker.recover_expired_leases(now=now) == 1
    with job_db() as db:
        job = db.get(BackgroundJob, job_id)
        task = db.get(AgentTask, task_id)
        assert job is not None and job.state == "failed"
        assert task is not None and task.status == "failed"
        assert task.execution_owner_id is None and task.execution_token is None
        assert release_agent_task(
            db,
            AgentTaskReservation(
                task_id=task_id, owner_id="owner", token="crashed-task-token", generation=2, lease_seconds=10,
            ),
        ) is False
