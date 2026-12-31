# P2.2.4.6 M1.2 — Independent Verification of M1.1 Remediation

**Date:** 2026-12-31  
**Repository / branch:** `MehulkumarRVU/ORBIT` / `main`  
**Scope:** Independent verification of the two M1.1 blockers and confirmation that delegation remains disabled. This report does not authorize M2.

## Verdict

**CONDITIONAL APPROVAL — M1.1 closes both medium blockers within the documented admission-only scope.** The two deferred low-risk gaps below do not expose a reachable M1 child-execution or parent-resumption path. They must be closed before nested admission, child execution, or parent resumption is enabled.

No Critical, High, or remaining Medium implementation finding was confirmed.

## Method

Read the M1 independent review, M1.1 remediation report, M1 implementation report, and current project status. Independently inspected actual guard, orchestrator, reservation, job service, admission, checkpoint, worker, API, registry, migration and test code. Used disposable SQLite databases only; no source, schema, migration, production database, or dependency was changed.

Re-ran the focused and complete backend suites, desktop suite, standalone TypeScript check, production build, and `git diff --check`. In additional isolated probes, reproduced the admitted-child rejection using both fresh and already-loaded SQLAlchemy sessions. To test malformed persisted checkpoint rows, the append-only update trigger was dropped only in a disposable test database; the production schema and triggers were untouched.

## M1-01 — Protect delegated AgentTask lineage

### Entry points and findings

- The authenticated synchronous endpoint is `execute_agent_task` in `backend/app/api/v1/tools_and_agents.py:130-146`. It calls `AgentOrchestrator.execute`; a `PermissionError` becomes HTTP 409 before a task response is returned.
- The service guard is `AgentOrchestrator.execute` in `backend/app/agents/orchestrator.py:284-298`. It owner-loads the task and checks delegated lineage before terminal handling, registry pinning, authorization, reservation, execution creation, checkpointing or task writes.
- Ordinary background enqueue is `JobService.create_agent_execution` in `backend/app/jobs/service.py:102-140`. It takes SQLite's immediate write reservation at lines 124-130, owner-loads the task, and rejects a delegated task before enqueue or task mutation.
- `reserve_agent_task` in `backend/app/agents/task_reservation.py:56-100` enforces the invariant in the atomic `UPDATE`: owner must match and no owner-matched `AgentDelegation.child_task_id` may reference the task. This covers direct reservation calls and is the lower-level protection if a caller skips the orchestrator check.
- `backend/app/agents/guards.py:9-31` checks the persistent owner-matched edge first, then fails closed for a current persisted execution that is parented or still `admitted`. The edge check remains effective if `last_execution_id` was changed.
- Checkpoint append/finalization paths in `backend/app/agents/checkpoints.py:206-287,327-377` require a live running job and task reservation, matching task/execution IDs and generations. Admitted child records are planned and their child job is not running, so those paths cannot complete a child directly under M1 state.
- `JobWorker._claim_one` excludes `delegated_agent_task_execution` from both candidate selection and claim update (`backend/app/jobs/worker.py:601-626`).
- Emergency Stop can mark an admitted child cancelled, but does not complete it or replace its execution pointer (`backend/app/security/emergency_stop.py:78-101`). Owner cancellation likewise does not provide an execution path.

### Reproduction and bypass attempts

The focused regression `test_admitted_child_rejected_by_sync_orchestrator_service_and_reservation_without_mutation` (`backend/tests/test_delegation_admission.py:372-413`) creates a child using the actual M1 admission function, then attempts the synchronous orchestrator, direct reservation, and ordinary job service. It snapshots and rechecks task status/pointer/token/generation, child execution identity/status/version, edge state and IDs, child job state/ownership, checkpoint count, and daily delegation quota.

I independently exercised fresh and stale SQLAlchemy sessions holding the child task object. Both calls to `AgentOrchestrator.execute` raised `PermissionError`; direct `reserve_agent_task` from the stale session returned no reservation. No child execution or new job was created. The HTTP route maps the same orchestrator rejection to 409; the route itself performs no writes before calling the orchestrator.

No alternate application route accepting a child job type or invoking `admit_children` was found. The worker's explicit type exclusion is present at both SQL predicates. No route or worker path was found that resumes a `waiting_children` parent.

**Assessment:** M1-01 is fixed and independently verified. Ordinary paths reject before mutations; lower-level reservation also rejects atomically. The direct helper cannot prevent arbitrary trusted in-process code from issuing manual SQL, which is outside the application API boundary.

## M1-02 — Canonical queue capacity

`Settings.job_max_pending` is the canonical `ORBIT_JOB_MAX_PENDING` setting, default 100, constrained to 1–1000 (`backend/app/core/config.py:41`). The API passes that setting to `JobService` (`backend/app/api/v1/tools_and_agents.py:179`). `count_pending_jobs` at `backend/app/jobs/service.py:36-54` is shared by ordinary enqueue and delegation and counts exactly owner-scoped `queued`, `running`, and `retry_wait` jobs.

Admission (`backend/app/agents/delegation.py:96-98,123-130`) holds `BEGIN IMMEDIATE` through the count and all writes. After `_assert_live_claim` proves the parent job is running, the projected post-yield count is `current_pending - 1 + child_count` (`delegation.py:295-296`). This is consistent with ordinary semantics: the parent transitions from running to `waiting_children`, which ordinary enqueue does not count; each new child job is queued and does count. Root active-job accounting separately includes `waiting_children` at `delegation.py:283-290` and is not substituted for owner queue capacity.

### Independent reproduction/test results

- `test_child_admission_uses_configured_pending_limit_at_and_over_boundary` (`backend/tests/test_delegation_admission.py:416-470`) covers limits 25, 100 and 125. Each case accepts exactly at the post-yield boundary and rejects one above it.
- `test_concurrent_child_admissions_are_serialized_at_configured_capacity` (`...:472-498`) starts two running parents at capacity 2 and concurrently admits one child for each. Both transactions serialize and the final pending count remains exactly 2, with two child edges and two charges.
- `test_queue_rejection_rolls_back_child_quota_checkpoint_and_parent_yield` (`...:500-530`) injects a SQLite trigger failure at the final parent job transition. Request, edge, child task/execution/job, checkpoint and quota writes roll back; parent task/job remain running.
- Existing `test_concurrent_identical_admission_has_one_batch_and_one_charge` (`...:242-262`) independently verifies duplicate same-key requests do not double-charge.

Ordinary enqueue uses the same pending-state helper and its own `BEGIN IMMEDIATE` before check/insert (`backend/app/jobs/service.py:124-173`). Thus ordinary and child admission serialize on SQLite's writer lock and use matching owner/state semantics. The concurrency test exercises two child admissions; the ordinary-enqueue consistency is verified by the shared helper and transaction inspection rather than a mixed-path race test.

**Assessment:** M1-02 is fixed and independently verified for configured thresholds below, equal to and above 100, plus concurrent child admission and full rollback. No double counting or undercounting was found for the state transition performed by this admission transaction.

## Checkpoint provenance

Admission loads the checkpoint by owner, execution and expected version, then requires the exact current job ID, task ID, ownership generation, reservation generation, an explicitly allowed safe phase (`ready`, `attempt_started`, or `step_completed`), and matching task-step digest (`backend/app/agents/delegation.py:239-252`). The parent execution is separately checked for owner/task/job/status/generation/checkpoint version at lines 205-219. All of this occurs before quota or child writes.

An isolated disposable-database probe forced persisted checkpoint mismatches and attempted admission for each case:

| Probe | Result |
|---|---|
| Different but valid job ID | `ExecutionFenceLost`; no request committed |
| Different but valid task ID | `ExecutionFenceLost`; no request committed |
| Mismatched job generation | `ExecutionFenceLost`; no request committed |
| Mismatched reservation generation | `ExecutionFenceLost`; no request committed |
| `dispatching` phase | `ExecutionFenceLost`; no request committed |
| Unknown phase | `ExecutionFenceLost`; no request committed |
| Incorrect task-step digest | `ExecutionFenceLost`; no request committed |
| Stale expected checkpoint version | `ExecutionFenceLost`; no request committed |

The append-only update trigger was removed only inside the disposable DB to construct otherwise-unwritable bad rows. Existing idempotent replay coverage returns the existing request/child identities without charging quota again; replay is checked before live-fence validation, but performs no state mutation and cannot execute or resume anything.

**Assessment:** no checkpoint-provenance bypass was reproduced. Validation is fail-closed for stale, mismatched, unsafe, unknown and malformed persisted values.

## Deferred risks and M1 scope

### Low — nested root-edge validation

`admit_children` validates that the root row exists, is same-owner, self-rooted and depth zero (`backend/app/agents/delegation.py:270-280`). For a hypothetical non-root parent it does not cross-check a canonical incoming `AgentDelegation` edge. That could make root-scoped accounting unreliable if a non-root execution could reach nested admission. In the current M1 runtime, however, the child jobs are unclaimable, no child execution or nested admission caller exists, and the shipped default registry denies delegation. Current reachable parent executions are root executions created by the ordinary orchestrator. This gap does **not** compromise M1's admission-only safety scope; it is a blocking prerequisite before nested admission or child execution is enabled.

### Low — representative pre-M1 migration evidence

The M1 test `test_delegation_schema_migration_is_idempotent` (`backend/tests/test_delegation_admission.py:279-307`) initializes the fresh M1 schema repeatedly. It does not construct a representative database at the exact pre-M1 AgentExecution/Checkpoint schema and verify the additive upgrade. M1.1 adds no schema or migration. The known SQLite ALTER-added `root_execution_id` FK difference remains. This is a verification gap, not a newly observed M1.1 data-loss defect; the full regression suite passed and current M1 admission checks the root row. It does not make the current disabled-child scope unsafe, but a pre-M1 fixture should be added before relying on nested lineage or expanding migrations.

No historical root or child relationship is asserted by this review where it cannot be reconstructed.

## Feature isolation

- No public child-admission endpoint or frontend delegation action exists. `admit_children` is an internal service and the existing orchestrator does not call it.
- Child jobs use the distinct type `delegated_agent_task_execution`; both worker claim SQL predicates exclude it (`backend/app/jobs/worker.py:612,626`).
- Ordinary enqueue accepts only `agent_task_execution` and now rejects tasks with child lineage.
- Job transition rules permit `waiting_children` only to become cancelled or failed (`backend/app/jobs/service.py:25-34`); there is no transition to queued/running and no resume implementation.
- Child definitions are admission records only. No child tool dispatch, provider invocation, or automatic execution was found.

## Test execution

| Command/check | Result |
|---|---:|
| `python -m pytest -p no:cacheprovider -q --basetemp .pytest-verification-M1-2 tests/test_delegation_admission.py tests/test_jobs.py` | **81 passed in 66.13s** |
| `python -m pytest -p no:cacheprovider -q --basetemp .pytest-verification-M1-2` | **168 passed in 77.14s** |
| Desktop `npm.cmd test -- --run` | **18 passed across 3 files** |
| `npx.cmd tsc --noEmit` | **passed** |
| Desktop `npm.cmd run build` | **passed**, 1,590 modules transformed |
| `git diff --check` | **passed** |

The desktop test/build needed the authorized environment because sandboxed esbuild cannot read the Vite configuration through its parent directory. No Code Integrity or execution-policy settings were changed. Backend and adversarial probes used disposable SQLite files under the backend test directory; they did not touch a production database or invoke external effects.

## Finding classification

- **Critical:** none.
- **High:** none.
- **Medium:** none remaining from M1.1.
- **Low / deferred:** nested root-edge validation before nested admission; representative pre-M1 migration test before depending on legacy root linkage.

## Final recommendation

**CONDITIONAL APPROVAL — M1.1 is safe within its documented admission-only scope.** The two low-severity gaps are explicitly deferred and do not currently provide a route to execute children or resume parents. Close both before authorizing M2 work that depends on nested lineage or legacy migration guarantees. This is not production-readiness approval for end-to-end delegation.
