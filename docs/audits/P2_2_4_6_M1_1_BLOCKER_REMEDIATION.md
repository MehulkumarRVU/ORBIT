# P2.2.4.6 M1.1 — Blocker Remediation

**Date:** 2026-12-31  
**Scope:** Close M1-01 and M1-02 from `P2_2_4_6_M1_INDEPENDENT_REVIEW.md`. Delegation remains disabled.

## Summary

Both medium blockers are addressed at shared backend boundaries. An admitted child task cannot be consumed by ordinary synchronous orchestration, ordinary background enqueue, or task reservation. Child admission now uses the canonical `ORBIT_JOB_MAX_PENDING` setting and the same owner-scoped pending states as ordinary job creation. Admission and ordinary enqueue both serialize capacity decisions with SQLite `BEGIN IMMEDIATE`.

No schema or migration changed. No public admission API, child execution, child-job worker claim, parent resumption, or tool dispatch was added.

## Blocker 1 — delegated AgentTask lineage

### Paths inspected

- `backend/app/api/v1/tools_and_agents.py` exposes the ordinary synchronous execution route, which calls `AgentOrchestrator.execute`.
- `AgentOrchestrator.execute` is the synchronous path that creates a new root `AgentExecution`, changes `AgentTask.last_execution_id`, and ultimately marks the task complete.
- `JobService.create_agent_execution` is the ordinary background enqueue path.
- `reserve_agent_task` is the shared atomic task-consumption boundary used by synchronous and background orchestration.
- `JobWorker._claim_one` excludes `delegated_agent_task_execution` from both claim predicates. This remains unchanged.
- The M1 admission transaction creates the child task, admitted execution, queued child job and canonical `AgentDelegation` edge together.

### Remediation

`is_delegated_child_task` in `backend/app/agents/guards.py` identifies a child from the owner-matched canonical delegation edge, with a fail-closed fallback for a task whose current execution is parented or still `admitted`.

The synchronous orchestrator rejects the child immediately after owner-scoped task lookup, before registry pinning, authorization decisions, reservations, execution creation, checkpoint writes or task mutations. `JobService.create_agent_execution` rejects inside its serialized admission transaction before enqueue or task mutation. `reserve_agent_task` repeats the invariant in its SQL `UPDATE` predicate, owner-scopes the task row, and rejects any task referenced by a delegation edge. This is the transaction-level protection against a caller that bypasses the route or races a higher-level check.

The guard is deliberately based on the persistent edge, not merely `last_execution_id`: a child cannot become ordinarily executable if that pointer is changed accidentally. The existing child job remains unclaimable by `JobWorker`.

### Regression evidence

`test_admitted_child_rejected_by_sync_orchestrator_service_and_reservation_without_mutation` admits a child through the real M1 admission function, attempts synchronous execution, reservation and ordinary enqueue, and verifies the task status/pointer/token/generation, child execution status/version/parent, edge status and IDs, queued job ownership, checkpoint count and delegation quota are unchanged. The orchestrator rejection occurs before any tool dispatch; no child tools are available or executed in this milestone.

## Blocker 2 — configured queue capacity

`delegation.py` no longer contains a hard-coded owner cap. It reads `get_settings().job_max_pending`, the existing setting backed by `ORBIT_JOB_MAX_PENDING` (default 100, range 1–1000). Both ordinary enqueue and child admission use `count_pending_jobs` in `backend/app/jobs/service.py`, whose canonical owner-scoped states are `queued`, `running` and `retry_wait`.

Admission runs under its existing SQLite `BEGIN IMMEDIATE`. After validating that the parent job is live and running, it checks:

```text
pending_after_yield = current_pending - 1 + child_count
```

The `-1` is valid only because the parent has already passed the live running-job fence and the same transaction changes it to `waiting_children`, a state excluded by ordinary pending-capacity accounting. The child jobs enter as `queued` and count against the limit. Ordinary enqueue takes the same SQLite write reservation before capacity check and insert, so competing ordinary and child admissions serialize against the same count.

### Regression evidence

- Parameterized tests cover configured limits **25**, **100**, and **125**, accepting admission exactly at the post-yield boundary and rejecting one over it.
- A two-thread test begins with two running parents at a configured capacity of 2; both serialized admissions succeed, resulting in exactly two pending jobs and two quota charges, with no over-admission.
- A SQLite trigger injects failure at the final parent-job yield update. The admission transaction rolls back request, edge, child task, child execution, child job, checkpoint, quota change, and parent state transition. Counts and original parent states remain unchanged.

## Review follow-ups

The low checkpoint-provenance gap was safely tightened as part of validating this blocker’s transaction context. Before admission, the latest checkpoint must now match the current execution owner (existing query), job ID, task ID, exact current job ownership generation and exact task reservation generation. It must also use one of the explicitly safe phases `ready`, `attempt_started` or `step_completed`, and its task-step digest must match. `dispatching`, unknown phases, mismatched IDs, and stale-generation checkpoints fail closed. No checkpoint is written on a rejection.

The nested root-lineage cross-check remains **deferred**. M1 currently has no child execution or nested admission path; before either is authorized, the parent’s non-root lineage must be validated against its canonical `AgentDelegation` edge. No nested lineage was inferred or declared verified here.

Representative migration testing from a pre-M1 database also remains **deferred**. This remediation is schema-free and leaves the existing M1 additive/idempotent migration history unchanged. Existing M1 migration-test limitations remain as described in the independent review.

## Verification

| Check | Result |
|---|---:|
| Focused delegation and job suites (`tests/test_delegation_admission.py tests/test_jobs.py`) | **81 passed** |
| Full backend suite (`python -m pytest -p no:cacheprovider -q --basetemp .pytest-remediation-M1-1`) | **168 passed in 91.38s** |
| Desktop suite (`npm.cmd test -- --run`) | **18 passed across 3 files** |
| TypeScript (`npx.cmd tsc --noEmit`) | **passed** |
| Production frontend build (`npm.cmd run build`) | **passed**, 1,590 modules transformed |
| `git diff --check` | **passed** |

The first sandboxed desktop test startup was denied access to esbuild’s parent directory; rerunning the same suite in the authorized environment passed. Tests used disposable SQLite databases. No production database or external side effect was used.

## Files changed for M1.1

- `backend/app/agents/guards.py` (new): shared child-task classification.
- `backend/app/agents/orchestrator.py`: reject ordinary synchronous child consumption.
- `backend/app/agents/task_reservation.py`: owner-scoped, edge-aware atomic reservation predicate.
- `backend/app/jobs/service.py`: reject ordinary enqueue and share pending-capacity query.
- `backend/app/agents/delegation.py`: configured capacity and strict checkpoint provenance.
- `backend/tests/test_delegation_admission.py`: lineage, capacity, concurrency and rollback regressions.
- `docs/audits/P2_2_4_6_M1_1_BLOCKER_REMEDIATION.md`.
- `docs/development/PROJECT_STATUS.md`, `README.md`, and `TECH.md`: status and current behavior.

Other pre-existing uncommitted P2.2/M1 files were preserved. Nothing was staged, committed, pushed, reset, cleaned, or discarded.

## Remaining limits and gate

Delegation is still disabled for normal product use. No public API creates child admissions; child jobs remain unclaimable; no child executes; and no parent resumes. Nested root-edge validation and pre-M1 migration evidence remain open before future child execution/resumption work. This report does not approve M2 or claim production readiness.
