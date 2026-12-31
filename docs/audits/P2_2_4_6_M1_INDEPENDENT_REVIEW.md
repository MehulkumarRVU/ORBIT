# P2.2.4.6 M1 Independent Security and Correctness Review

**Review date:** 2026-12-31
**Repository:** `MehulkumarRVU/ORBIT`
**Branch / HEAD:** `main` / `eb6d089`
**Scope:** M1 deterministic child-admission foundation only.
**Verdict: BLOCK** — two medium-severity correctness/resource-control findings should be fixed before progressing to child execution or parent resumption.

## Worktree and method

The initial worktree already contained the uncommitted M1 implementation and documentation. Those changes were preserved. This review did not modify application code, schema, migrations, tests, or dependencies; it adds this report only. A disposable in-memory SQLite experiment exercised the synchronous AgentTask execution path. The full test suite used a disposable directory at `backend/.pytest-review-M1`; it was left in place as requested. No production database or external side effect was used.

Reviewed the M1 implementation report and project status; P2.2.4.4 architecture, security review, and design remediation; and P2.2.4.5 implementation and verification reports. Inspected the actual admission, checkpoint, orchestrator, API, worker, job service, registry, model, migration, Emergency Stop, and test code.

## Findings

### Medium — M1-01: Existing synchronous execution can consume an admitted child task and sever its lineage

**Files:** [orchestrator.py](../../backend/app/agents/orchestrator.py#L283), [tools_and_agents.py](../../backend/app/api/v1/tools_and_agents.py#L104), [MemoryAndAgentsView.tsx](../../apps/desktop/src/pages/MemoryAndAgentsView.tsx#L449), [delegation.py](../../backend/app/agents/delegation.py#L344).

The worker excludes `delegated_agent_task_execution` at both claim predicates in `backend/app/jobs/worker.py:612,626`. That does not protect the synchronous route. `AgentOrchestrator.execute()` only returns early for `cancelled`, `completed`, or `failed` tasks (`orchestrator.py:297`). An admitted child is created as a `planned` `AgentTask`, with `steps_json="[]"` and `last_execution_id` set to the already-persisted child execution (`delegation.py:344-351`). The synchronous path accepts the planned task, reserves it, creates a new root `AgentExecution`, and overwrites `last_execution_id` (`orchestrator.py:350,399-415`). It then completes the empty step list.

The owner-scoped task list returns all owner tasks (`orchestrator.py:152`, `tools_and_agents.py:104`); the desktop task view renders Run buttons without excluding admitted child tasks (`MemoryAndAgentsView.tsx:449-485`). Therefore, after an internal admission call creates a child, the existing endpoint/UI can execute that task without the delegated job being claimed. In the present M1 shape this does not dispatch a tool because the child step list is empty, but it marks the child complete with zero steps, overwrites its logical execution pointer with an unrelated root execution, leaves the original child execution and edge admitted, and leaves the child job queued and parent waiting.

**Reproduction:** an in-memory SQLite experiment seeded a planned child task with `last_execution_id` pointing to an `AgentExecution(status="admitted", parent_execution_id=<root>)`, then called the actual `AgentOrchestrator.execute()` path. Observed: task status became `completed`; `last_execution_id` changed; the original child execution remained `admitted`; the resulting task had zero steps. The result is recorded directly from the isolated run; no repository test or production DB was changed.

**Required remediation:** make the synchronous route and orchestrator reject a task whose current execution is admitted/delegated or whose canonical delegation edge identifies it as a child. Preserve the admitted execution pointer until a separately authorized child handler owns it. Add API and UI regressions asserting no task, execution, edge, or job mutation when a child is submitted to the synchronous endpoint. Keep the worker exclusion.

### Medium — M1-02: Child admission ignores the configured global pending-job limit

**Files:** [delegation.py](../../backend/app/agents/delegation.py#L44), [delegation.py](../../backend/app/agents/delegation.py#L287), [config.py](../../backend/app/core/config.py#L41), [tools_and_agents.py](../../backend/app/api/v1/tools_and_agents.py#L179), [service.py](../../backend/app/jobs/service.py#L81).

`ORBIT_JOB_MAX_PENDING` is configurable from 1 to 1000 and is passed to `JobService` for normal job creation. Admission instead hard-codes `_MAX_ACTIVE_OWNER_JOBS = 100`. With a configured limit of 1 and one active parent job, a one-child admission sees `active_owner_jobs + child_count == 2`, which is below 100, and can commit a second active job. Batches can add up to three children. The root limit does not protect the owner-wide configured queue ceiling.

**Evidence:** source comparison confirms the settings value is used by the normal enqueue endpoint but is not supplied to `admit_children`; admission compares only with the constant. The current default of 100 masks the mismatch unless an operator configures a smaller value. No test sets a low configured limit and attempts admission.

**Required remediation:** use the same configured queue-capacity policy and active-state accounting as ordinary enqueue, including waiting jobs according to the adopted contract. Test `max_pending=1` with a running parent and concurrent child submissions; rejected batches must leave no request, child, checkpoint, task, job, or quota mutations.

### Low — L-01: Checkpoint provenance validation is weaker than the resume boundary

**File:** [delegation.py](../../backend/app/agents/delegation.py#L243).

Admission checks checkpoint owner, execution ID, version, non-`dispatching` phase, and task-step digest. It does not compare the checkpoint’s `job_id`, `task_id`, `ownership_generation`, or `reservation_generation` to the currently fenced parent. It also rejects only `dispatching`, rather than explicitly accepting the known safe phases (`ready`, `attempt_started`, `step_completed`) used by the P2.2.4.5 resume path. Normal app-created checkpoints appear to carry the correct values, and append-only triggers reduce post-insert mutation, so no exploit was reproduced. Malformed or mismatched rows inserted by a future code path could pass more validation than the durable-resume path permits.

**Recommendation:** reuse or mirror the checkpoint identity/generation checks in `start_or_resume_background_execution`; allow only enumerated safe phases and add mismatch/unknown-phase tests.

### Low — L-02: Nested root lineage is not cross-checked against the canonical parent edge

**File:** [delegation.py](../../backend/app/agents/delegation.py#L263).

The service requires a same-owner root execution whose `root_execution_id` is self and whose depth is zero. For a non-root parent it requires a non-null root ID, but does not verify that an `AgentDelegation` edge connects the parent to its persisted `parent_execution_id` with the same owner, root, child execution, task, and depth. Generated M1 children are written consistently in one transaction, and no child can currently become a running parent through the worker. No forged lineage was reproduced through an exposed API. Still, root-scoped descendant and active-job limits rely on this provenance; verify the canonical edge before nested admission is enabled.

### Low — M1-specific legacy migration evidence is incomplete

`test_delegation_schema_migration_is_idempotent` calls `init_db()` repeatedly on an already fresh M1 schema and checks the new objects. Existing full-suite legacy tests cover older migrations, but there is no focused test starting from a representative pre-M1 database with existing `agent_executions` and `agent_execution_checkpoints`, then verifying row preservation and the new columns/request table/checkpoint FK. `init_db` adds `root_execution_id` with `ALTER TABLE`; as expected for additive SQLite migration, existing databases do not gain the model-declared self-FK on that added column. Runtime admission checks the referenced root row, but this difference should be explicit and covered.

## Verified behavior and attack questions

- **Duplicate admission/double charging:** `BEGIN IMMEDIATE`, prior request lookup, unique request constraints, and quota update are in one transaction. Identical concurrent submissions produced one request/edge and one quota charge in `test_concurrent_identical_admission_has_one_batch_and_one_charge` (test file line 238). Changed content is rejected. No duplicate/double-charge issue was reproduced.
- **Stale owner/job/task lease:** `_assert_live_claim` checks the current job owner/resource/state/token/generation/expiry/cancellation and task owner/status/reservation token/generation/expiry; the execution query also checks owner/task/job/status/generation/checkpoint version. The in-memory fence-lost guard is present. No stale-live-lease acceptance was reproduced. Focused tests do not independently vary each stale token/generation/expiry dimension.
- **Checkpoint CAS and partial commit:** the service uses one `BEGIN IMMEDIATE`; request/quota/children/edge/checkpoint and parent CAS updates share the session transaction, and exceptions roll it back. Flushes are dependency ordered. Parent job/task/execution state changes are checked for one-row CAS success before commit. No partial commit was observed. There is no injected commit failure after child inserts in the M1 test file.
- **Idempotency:** concurrency test passed; identical retries return prior IDs before quota charge, and request-hash mismatches reject. The replay path is read-only.
- **Registry and permission/privacy:** exact enabled registry version and persisted fingerprint are checked; parent definition must opt into policy v1 and allow each child; child categories are intersected with parent definition and execution context; provider/privacy are narrowed; context remains `none`. Default `orbit.generalist` does not opt in. No child tool is authorized by admission.
- **Emergency Stop/cancellation:** admission checks persisted active control state and `SecurityAuthority`; the isolated Emergency Stop test denies admission. Parent cancellation cascades to admitted queued children. These do not revoke already-started external actions, though M1 has no child dispatch.
- **Premature worker claim:** both `_claim_one` candidate and claim-update predicates exclude the exact delegated job type. The focused test confirms `_claim_one()` returns no child claim. This protection does not cover the separate synchronous API path in M1-01.
- **Parent resumption:** no resumption path was found. `waiting_children` is not a claimable state; `JobService` allows only cancellation/failure out of it; no code transitions it to queued. The synchronous endpoint cannot reserve a waiting parent because task reservation accepts only planned/awaiting-approval tasks. M1-01 affects child task execution/status, not parent resume.
- **Authorization through direct calls:** the internal admission function still requires persisted parent state, a live matching job/task fence, registry allowlist, Emergency Stop/SecurityAuthority and daily quota. It has no public route and does not call ToolRegistry. Its Python arguments are constructible in-process, but identifiers are cross-checked against persisted rows. The service is not a substitute for authorization at a future child dispatch boundary.

## Migration and compatibility assessment

`init_db` creates the two additive delegation tables, indexes and immutable request triggers; adds nullable checkpoint request linkage and execution root/depth columns; backfills only records with no parent to self-root; and replaces the active-job index and job transition trigger to include `waiting_children`. Repeated initialization on a fresh M1 schema passed. No data rewrite of existing tasks/executions/checkpoints is intended, and no historical child relationship is fabricated. Existing job cancellation and Emergency Stop state transitions accept the new waiting state. The legacy-schema evidence gap above remains.

## Test results

| Check | Result |
|---|---|
| M1 focused tests | **10 passed** in the implementation run. |
| Full backend suite | First attempt using `C:\Temp` failed during setup because Windows denied directory creation; rerun with `python -m pytest -p no:cacheprovider -q --basetemp .pytest-review-M1` from `backend/`: **162 passed in 91.76s**. |
| Desktop tests | **18 passed across 3 files** (`npm.cmd test`). |
| Explicit TypeScript check | `npx.cmd tsc --noEmit` passed. |
| Production frontend build | `npm.cmd run build` passed; Vite transformed 1,590 modules. |
| `git diff --check` | Passed before this review report was added; rerun after writing the report. |

The desktop test/build commands needed the authorized environment because sandboxed esbuild could not read the existing Vite config through its parent path. No execution policy or Code Integrity setting was changed.

## Required conditions before progression

1. Close M1-01 by preventing synchronous execution/status mutation of admitted delegated child tasks and verify the API/UI regression.
2. Close M1-02 by enforcing configured owner-wide pending capacity atomically with admission and add limit/concurrency coverage.
3. Before nested admission or recovery work, validate checkpoint generation/job/task provenance and verify each non-root parent against its canonical delegation edge.
4. Add representative legacy migration coverage for the new execution-root and checkpoint linkage migration.

## Final recommendation

**BLOCK.** M1 does not enable child tool dispatch or parent resumption through the worker, but the existing synchronous task endpoint can consume an admitted child task and destroy its execution lineage, and admission can exceed a configured global pending-job limit. Fix these before proceeding to child execution or parent resumption. No fixes were made during this review.
