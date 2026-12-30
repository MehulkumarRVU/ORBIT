# ORBIT — P2.2.4.5.1 Independent Verification & Final Reliability Gate

**Review date:** 2026-12-31
**Repository:** `MehulkumarRVU/ORBIT`
**Branch/revision:** `main` / `2644a2a53b59424d0aa950d017181537a5373d47`
**Fetched remote:** `origin/main` resolved to the same revision.
**Scope:** read-only implementation and test review; documentation reconciliation only. No source, schema, migration, test, dependency, or production-data changes were made.

## Verdict

**CONDITIONAL APPROVAL.** No Critical or High implementation defect was confirmed in the reviewed durable execution path. Atomic paired lease renewal, execution identity reuse, checkpoint append-only enforcement, and conservative recovery are supported by source inspection and passing isolated tests.

Two Medium verification gaps remain before calling this final reliability gate fully closed:

1. The suite does not inject a crash at every requested boundary through the real worker/orchestrator path, especially after an actual tool dispatch and before committing `step_completed`, and during terminal checkpoint persistence.
2. The suite does not directly mutate task steps after checkpoint creation or inject malformed/hash-mismatched checkpoint rows to assert fail-closed behavior. The inspected recovery/resume code contains digest and cursor checks, but direct regression evidence is absent.

These are test-evidence conditions, not confirmed unsafe replay behavior. No remediation was implemented in this read-only review.

## Repository and worktree verification

- Initial branch was `main`; local `HEAD` was `2644a2a53b59424d0aa950d017181537a5373d47`.
- Fetched `origin`; the remote `main` resolved to the same commit. No local changes were present before review.
- The commit is the previously pushed `feat: add durable agent execution foundation` commit. The repository remains on `main` tracking `origin/main`.
- `PROJECT_STATUS.md` contained stale opening text claiming an empty/unidentified repository and a P2.2.4.5 entry claiming changes were still uncommitted. Those current-status statements were corrected; older provenance notes remain historical and are identified as superseded.

## Files inspected

Implementation:

- `backend/app/agents/checkpoints.py`
- `backend/app/agents/orchestrator.py`
- `backend/app/agents/task_reservation.py`
- `backend/app/jobs/fencing.py`
- `backend/app/jobs/worker.py`
- `backend/app/models/entities.py`
- `backend/app/core/database.py`
- `backend/app/tools/registry.py`
- `backend/app/agents/registry.py`
- `backend/app/security/authority.py`
- `backend/app/security/emergency_stop.py`

Tests and documentation:

- `backend/tests/test_jobs.py`
- `backend/tests/test_agent_registry.py`
- `backend/tests/test_security_authority.py`
- `docs/audits/P2_2_4_5_DURABLE_EXECUTION_FOUNDATION.md`
- `docs/audits/P2_2_3_3_INDEPENDENT_VERIFICATION.md`
- `docs/audits/P2_2_2_4_FINAL_VERIFICATION.md`
- `README.md`, `TECH.md`, and `docs/development/PROJECT_STATUS.md`

## Verification methodology and commands

All database behavior was exercised by the checked-in tests against temporary SQLite databases. No production database or live external operation was used.

| Command | Actual result |
|---|---|
| `git fetch origin; git rev-parse HEAD; git rev-parse origin/main` | Fetch succeeded; both revisions were `2644a2a53b59424d0aa950d017181537a5373d47`. |
| `python -m pytest -p no:cacheprovider -q` (from `backend`) | First attempt: **24 passed, 118 errors** because pytest could not create/use `C:\Users\kumar\AppData\Local\Temp\pytest-of-Mehul` (`PermissionError`). This was an environment setup failure, not a suite pass. |
| `python -m pytest -p no:cacheprovider --basetemp=.pytest-p2-2-4-5-1 -q` (from `backend`) | **142 passed in 55.46s**. |
| `npm.cmd test` (from `apps/desktop`) | Initial sandbox attempt failed when esbuild could not read above the workspace. Authorized rerun: **3 files passed, 18 tests passed**. |
| `npm.cmd run build` (from `apps/desktop`) | **Passed**: TypeScript check and Vite production build, 1,590 modules transformed. |
| `git diff --check` | Passed after documentation changes; line-ending warnings may be printed by Git on Windows. |

PowerShell’s `npm.ps1` shim is subject to machine script policy, so `npm.cmd` was used. No policy or Code Integrity setting was changed.

## Finding-by-finding results

### Critical

None confirmed.

### High

None confirmed.

### Medium

**M-01 — Crash-boundary test matrix is incomplete.**
`backend/tests/test_jobs.py::test_real_worker_resumes_same_execution_after_committed_step_checkpoint` runs a real worker/orchestrator path, interrupts after the first `step_completed` commit, recovers the job, and verifies the same `AgentExecution` ID and remaining-step behavior. `test_agent_dispatching_checkpoint_is_not_automatically_replayed` verifies recovery rejects a persisted `dispatching` phase, but it constructs that phase directly rather than injecting a crash immediately after a real side effect. The suite also does not inject interruption at every requested boundary (after execution row creation, after ready checkpoint, between final step completion and terminal commit, and during terminal checkpoint commit).

**Evidence and code assessment:** `start_or_resume_background_execution` creates execution identity and ready checkpoint in one transaction (`checkpoints.py`); the orchestrator appends `dispatching` before tool execution and appends `step_completed` after the returned result (`orchestrator.py`); recovery only schedules safe checkpoint phases and classifies `dispatching` as uncertain (`worker.py`). This is conservative by inspection, but the full crash matrix is not empirically demonstrated.
**Minimal closure:** add isolated fault-injection tests at the missing boundaries, asserting no duplicate dispatch, no terminal-state split, and no stale-worker state overwrite.

**M-02 — Checkpoint corruption/task mutation regression cases are missing.**
The implementation checks checkpoint version against `AgentExecution.checkpoint_version`, task-step SHA-256 against the persisted `AgentTask.steps_json`, owner/job/task/execution identity, generation bounds, and cursor range (`checkpoints.py`; recovery checks the hash and phase in `worker.py`). Append-only SQLite triggers and unique `(execution_id, version)` index are installed by `init_db`. Existing tests cover append-only update rejection, ordering, stale writer fencing, missing/uncertain dispatch behavior, and repeated migration. They do not directly test task-step changes after a checkpoint, mismatched checkpoint hash, out-of-order inserted version, malformed cursor/phase, or `PRAGMA foreign_key_check` on the checkpoint table.

**Evidence and code assessment:** the checks observed should reject digest/cursor mismatches at resume, while SQLite constraints/triggers provide DB-level append-only/version protections. Recovery may first enqueue a malformed-but-phase-safe checkpoint and then fail it when the worker validates the cursor; this remains fail-closed, though the test should prove the terminal outcome.
**Minimal closure:** add disposable-DB adversarial cases for altered task JSON, digest mismatch, invalid cursor/phase, duplicate version, and checkpoint foreign-key integrity; assert no tool dispatch and a terminal safe failure.

### Low

**L-01 — Current project status was contradictory to GitHub.**
The beginning of `PROJECT_STATUS.md` and the P2.2.4.5 section said no canonical remote was identified and the work was uncommitted/unpushed. Fetch verified `origin/main` at the durable-execution commit. The current summary and P2.2.4.5.1 section were updated. Older Sprint 2 provenance notes are historical and superseded for current Git state.

No other low-severity implementation defect was confirmed.

## Technical verification

### Atomic heartbeat

`JobLeaseFence.assert_owned` obtains `BEGIN IMMEDIATE`, calculates one shared UTC expiry, then CAS-updates the job using owner/state/token/generation/live expiry/no-cancellation predicates. When task reservation is bound, a second CAS checks task ID/owner/status/token/generation/live expiry. It commits only after both succeed; if either CAS fails or SQLAlchemy raises, it rolls back. Failure permanently marks the in-memory fence lost, preventing subsequent dispatch. Tests cover success, forced job-side generation failure, forced task-side failure with rollback, and injected task-update DB error with rollback.

Because SQLite serializes writers, heartbeat and recovery cannot interleave inside these write transactions. The supported deployment remains one process/worker; this is not a distributed lock guarantee.

### Execution identity and duplicate resume

`AgentTask.last_execution_id` and `AgentExecution.job_id` bind the logical run. `BackgroundJob.ownership_generation` identifies worker attempts; `AgentExecution.id` is kept stable. Resume validates owner/task/job, agent ID/version/fingerprint, privacy ceiling, checkpoint pointer and task digest. `BEGIN IMMEDIATE` plus state/version checks prevents two attempts on the same generation from creating two executions. Tests cover one concurrent same-generation winner, stale generation checkpoint writes, and an actual worker restart/resume after a committed step checkpoint.

Synchronous execution retains its existing separate execution path and was exercised by the full suite. Checkpoint resume is for background execution only.

### Checkpoints and crash handling

Checkpoint rows are append-only under SQLite update/delete triggers and uniquely versioned per execution. Each append checks live job and reservation ownership, exact execution ownership generation, current `AgentTask.last_execution_id`, and expected checkpoint version in a short transaction. The step JSON digest and cursor are checked before resume.

The real worker/orchestrator restart test verifies completion after a committed step checkpoint. The uncertain-dispatch test verifies no retry from `dispatching`. The remaining M-01/M-02 tests are needed for stronger boundary-by-boundary evidence.

### Cancellation and Emergency Stop

Cancellation is checked by the job fence and by `SecurityAuthority` at the agent/tool path. ToolRegistry performs a fence check before authorization and again immediately before `_dispatch`; Emergency Stop and approval enforcement remain in the SecurityAuthority path. Recovery tests verify cancellation and Emergency Stop prevent a safe checkpoint from being automatically resumed. No arbitrary synchronous call or already accepted external side effect is forcibly rolled back.

### Migrations and existing data

`init_db` creates checkpoint table/indexes and triggers idempotently and adds execution checkpoint/generation columns if absent. Checkpoint rows reference job, task and execution with `ON DELETE RESTRICT`; execution history is retained. Existing data is not backfilled with fabricated checkpoints. `test_legacy_tool_audit_rows_survive_additive_execution_link_migration` calls `init_db` twice and checks old audit row retention; `test_legacy_sqlite_rows_are_backfilled_without_rewriting_payloads` also calls it twice. The full suite’s migration tests passed.

### Security boundaries

The reviewed paths preserve owner-scoped job/task/execution conditions, registry definition fingerprint/version checks, persisted privacy ceiling checks, SecurityAuthority, ToolRegistry, ApprovalRequest binding, DailyPolicyLimit, and Emergency Stop. No child delegation, parallel inference, new dependency, or external service was introduced.

## Residual limitations

- There is an unavoidable check-to-call interval between the last DB/security fence check and an OS/provider operation accepting the call. A started action may finish after cancellation, Emergency Stop, or lease loss.
- A crash after dispatch but before step completion is intentionally treated as uncertain and not automatically replayed. This can leave an operation completed while the task is failed for review.
- SQLite `BEGIN IMMEDIATE` supports the project’s single-process worker scope; multi-process ownership guarantees are not established.
- Durable human approval waiting is not implemented. Physical Windows/Tauri/WebView2 acceptance and actual external side-effect behavior were not tested.
- Automated tests are not a production-readiness certification.

## Final recommendation

**CONDITIONAL APPROVAL.** The checked-in implementation and current automated suites support the core claims for paired lease renewal, stable execution identity, append-only checkpoints, fencing, and fail-closed uncertain-dispatch recovery. Before marking P2.2.4.5.1 fully closed, add and run the focused tests listed in M-01 and M-02. No P2.2.4.6 or child-agent delegation work was started.

## P2.2.4.5.2 follow-up

The two Medium test conditions above were subsequently closed with isolated tests in `backend/tests/test_jobs.py`. The focused group passed 10 tests; the complete backend suite passed 152 tests; desktop, TypeScript, and production build checks also passed. See `docs/audits/P2_2_4_5_2_VERIFICATION_REPORT.md` for the follow-up methodology and results. This follow-up changes the current gate recommendation to **APPROVE** for the documented single-process SQLite scope; it does not establish production readiness or physical Windows acceptance.
