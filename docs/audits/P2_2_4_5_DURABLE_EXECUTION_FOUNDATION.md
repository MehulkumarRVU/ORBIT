# P2.2.4.5 — Durable Execution Foundation

**Scope:** atomic job/task lease renewal, stable background execution identity, append-only checkpoints, fenced updates and safe recovery. Child delegation, parallel execution and implicit context sharing were not implemented or enabled.

## Implementation

### Atomic heartbeat renewal

`JobLeaseFence.assert_owned()` now obtains SQLite's writer reservation with `BEGIN IMMEDIATE`, computes one UTC expiry after the lock is acquired, and conditionally renews both `BackgroundJob.lease_expires_at` and the bound `AgentTask.execution_lease_expires_at` in the same transaction. Both updates validate owner, running state, worker token, job generation, task reservation token/generation and live prior expiry; task reservation expiry cannot exceed the job expiry. If either update affects no row or SQLite raises an error, the transaction rolls back both changes and the fence stops dispatch.

An AgentTask reservation is bound to the job fence after reservation acquisition. Before that point, the worker renews only its claimed job row because no task reservation exists yet. Creating a reservation caps its initial expiry at the worker's latest confirmed job lease. The existing UTC SQLite adapter is used for both reservation and job lease reads/writes.

### Stable execution identity

Background AgentTask execution now creates one `AgentExecution` for the logical task and job, then reuses its ID on a verified resume. `BackgroundJob.ownership_generation` continues to identify a worker claim; `AgentExecution.ownership_generation` records which claim last acquired the logical execution. Resume checks exact owner, task, job, agent ID/version, definition fingerprint, privacy ceiling and current checkpoint. A second resume on the same generation is rejected. The synchronous execution path still creates and completes its execution as before and does not use checkpoints.

### Checkpoints

The new `AgentExecutionCheckpoint` records owner, job, task, execution, monotonically increasing version, job generation, reservation generation, phase, next step index, active step ID, SHA-256 digest of the task's existing persisted step JSON, and timestamp. A unique execution/version index and SQLite triggers reject checkpoint updates and deletes. Checkpoints contain no copied prompt, credentials, screenshot, tool arguments or output; existing AgentTask step JSON remains the result store.

The background orchestrator commits a `dispatching` checkpoint before each step/tool boundary, then commits `step_completed` with the sanitized result and next cursor. Terminal task/execution state and the terminal checkpoint are committed together. Every append checks the current job lease/token/generation, task reservation/token/generation, owner, execution generation and expected checkpoint version in one short `BEGIN IMMEDIATE` transaction. The step JSON digest is checked before resume.

### Recovery

Expired generic jobs retain their existing retry policy. Expired AgentTask jobs can resume only when task/job ownership is no longer live, registry identity still matches, the execution's checkpoint pointer matches the latest append-only row, its digest matches the persisted task steps, and the checkpoint proves the next step has not started (`ready`, `attempt_started`, or `step_completed`). Recovery clears only the observed expired reservation and changes the same logical execution to `recovery_required`; a later worker claim moves it back to `running` with a new job generation and appends an attempt-start checkpoint.

If the latest phase is `dispatching`, the external operation outcome may be uncertain. Recovery fails the task/job and never automatically replays that step. A task/execution already durably completed can reconcile its still-running job to succeeded. Missing, malformed, mismatched or legacy execution state without a valid checkpoint fails closed. Recovery and stale worker writes use owner/token/generation/expiry/version CAS conditions.

## Migration

`init_db` remains additive and idempotent:

- Adds `checkpoint_version` and `ownership_generation` to existing `agent_executions` if absent, defaulting to zero.
- Creates `agent_execution_checkpoints` with `RESTRICT` foreign keys to job, task and execution, plus unique version and lookup indexes.
- Creates append-only no-update/no-delete triggers for checkpoint records.
- Uses the existing `UTCDateTime` adapter for mapped job lease timestamps; SQLite's existing UTC wall-clock values need no data rewrite.

Existing execution/task IDs and records are preserved. No historical checkpoint or step cursor is fabricated. Legacy running work with no valid checkpoint is not resumed. The additive migration was exercised twice against a disposable legacy SQLite schema and preserved existing rows.

## Tests and verification

Focused coverage exercises paired heartbeat renewal, failure on either lease side with transaction rollback, injected transient SQLite update failure, stale generations, checkpoint ordering/append-only triggers, valid recovery, stale checkpoint writes, concurrent duplicate resume, owner cancellation and Emergency Stop during recovery. An end-to-end production worker/orchestrator test interrupts after a committed first-step checkpoint, simulates lease expiry/recovery and verifies the second worker retains the same AgentExecution ID and dispatches only the remaining step. Existing synchronous execution, background execution, P0/P1 security, reservation and recovery tests remain in the full regression suite.

Commands run (from the indicated directories):

| Command | Result |
|---|---|
| `python -m compileall -q app tests/test_jobs.py` (backend) | Passed. |
| `python -m pytest -p no:cacheprovider -q tests/test_jobs.py tests/test_agent_registry.py` (backend) | 68 passed at the focused integration checkpoint. |
| `python -m pytest -p no:cacheprovider -q` (backend) | **142 passed**. |
| `npm.cmd test` (desktop) | **18 passed across 3 files**. |
| `npm.cmd run build` (desktop) | TypeScript check passed; Vite production build passed (1,590 modules transformed). |
| `git diff --check` | Passed. |

Pytest temporary files were directed to a disposable directory inside the workspace because the default Windows temp directory is denied by the environment. Desktop commands used `npm.cmd`; PowerShell's `npm.ps1` shim is blocked by the machine's script policy. The standard sandbox initially denied esbuild access above the workspace, so desktop tests/build were rerun successfully in the authorized test context. No Code Integrity or execution policy was changed.

## Security guarantees preserved

- Emergency Stop, cancellation checks, `SecurityAuthority`, `ToolRegistry`, exact approval binding, DailyPolicyLimit and provider privacy ceiling code paths remain in force.
- Background task execution is owner-scoped and definition fingerprint/version-checked before resume.
- A job lease and task reservation either renew together or neither renews.
- Stale worker generations cannot renew leases, advance checkpoint versions or overwrite the current execution state.
- Checkpoints are append-only and avoid copying sensitive task content.
- No child agents, delegation, parallel inference, new provider, model, or dependency was introduced.
- No exactly-once external side-effect claim is made.

## Known limitations and residual risks

1. A crash after an external operation begins and before its `step_completed` checkpoint commits leaves the latest checkpoint `dispatching`; the task is failed for review and that operation is not retried automatically. A tool may have completed even though ORBIT cannot prove it.
2. A check-to-call race remains between the final fence/security check and a synchronous OS/provider operation. Cancellation, lease loss or Emergency Stop cannot roll back an operation already accepted.
3. Resume is only supported for valid checkpoints created by this implementation. Legacy executions without checkpoint history intentionally fail closed.
4. Durable human-approval waiting and child delegation are not part of this milestone. Jobs can still fail when a running task requires an unavailable durable approval wait.
5. SQLite single-process deployment remains the supported scope. `BEGIN IMMEDIATE` is not a distributed lock and does not support multi-process worker coordination as a guarantee.
6. Automated tests do not prove physical Windows automation behavior or production readiness. No production database or live external side effect was used for verification.

## Files changed for this milestone

- Backend: `app/agents/checkpoints.py`, `app/agents/orchestrator.py`, `app/agents/task_reservation.py`, `app/core/database.py`, `app/jobs/fencing.py`, `app/jobs/worker.py`, `app/models/entities.py`.
- Tests: `tests/test_jobs.py`, `tests/test_agent_registry.py`, `tests/test_security_authority.py`.
- Documentation: repository `README.md`, `TECH.md`, and `docs/development/PROJECT_STATUS.md`.

The shared worktree already contained uncommitted P2.2.4.3.1 work before this milestone. Those changes were preserved; no Git files were staged, committed or pushed.
