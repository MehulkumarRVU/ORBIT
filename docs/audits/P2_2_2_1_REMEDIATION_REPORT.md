# ORBIT P2.2.2.1 — Background Job Security & Concurrency Remediation

**Status:** Remediation implemented; independent review required. P2.2.3 has not started. No dependencies, Redis/Celery, commits, or pushes.

## Summary

This remediation closes the six findings in `P2_2_2_ADVERSARIAL_REVIEW.md` within the existing SQLite/job and SecurityAuthority architecture. Agent jobs remain a single allowlisted job type and the synchronous endpoint remains available. Safety checks now share the same AgentTask reservation across both invocation paths; background action dispatch additionally requires a current job generation/token/lease.

No external operation can be atomically combined with a SQLite transaction. A process launch or other already-dispatched effect may continue after Emergency Stop, lease loss, or process shutdown. This change fences **new** dispatches once ownership loss is observed; it does not undo an effect that already crossed the tool dispatch boundary and does not promise exactly-once execution.

## Original findings, individually

### 1. Expired lease did not fence an already-running handler — Fixed, with residual dispatch race

`backend/app/models/entities.py::BackgroundJob` now has `ownership_generation`. `JobWorker._claim_one` increments it atomically with token/state/lease claim. `backend/app/jobs/fencing.py::JobLeaseFence` verifies owner, token, generation, running state and unexpired lease in an atomic conditional update. The fence is passed into `AgentOrchestrator.execute` and `ToolRegistry.execute`; `ToolRegistry` invokes it before authorization and immediately again before `_dispatch`. Every task-step boundary also revalidates the task reservation. Heartbeat/lease uncertainty marks the fence lost; the handler is stopped at its next cooperative check. Terminal job updates require the same token and generation and a non-expired lease.

Expired running tasks are not automatically reclaimed. Recovery marks the job failed for review and marks its associated running AgentTask failed when its task lease expired. A stale worker’s token/generation cannot overwrite a newer job generation.

**Test:** `test_stale_worker_fence_blocks_dispatch_after_lease_recovery`, `test_old_fencing_generation_cannot_complete_new_lease`, and `test_tool_registry_checks_fence_immediately_before_dispatch` use disposable SQLite databases and mocked handlers/dispatch. The tests prove checks at the dispatch boundary and stale conditional updates fail.

**Residual:** A lease check and an external operation cannot be atomic. Stop/loss can occur after the last successful check and before the OS/provider effect begins. An already-started effect is not revocable. An operation blocking inside dispatch may finish; the next operation is fenced.

### 2. Synchronous and background execution could overlap — Fixed for new reservations

`backend/app/agents/task_reservation.py` implements a conditional SQLite reservation with owner, random token, monotonically increasing task generation, state and expiry. Both `AgentOrchestrator.execute` invocation paths use it: the background handler and `/agent/tasks/{id}/execute`. Re-entry fails closed while a current reservation exists. Terminal task states are no longer executable. Reservation release matches owner + token + generation and cannot clear a newer reservation. An interrupted running task is not automatically reclaimed after expiry because its side-effect outcome is uncertain.

**Test:** `test_agent_task_reservation_has_single_winner_and_fenced_release`, `test_synchronous_and_background_paths_share_task_reservation`, plus the existing synchronous approval/API regressions.

**Residual:** A pre-upgrade legacy `running` AgentTask with no reservation lease now fails closed rather than being replayed. Review/recovery is manual through a new task; no cancellation/reconciliation endpoint is introduced here.

### 3. Approval was not task/step bound — Fixed for agent-task approval flow

`ApprovalRequest` now carries `owner_id`, `agent_task_id` and `agent_step_id`. The additive `init_db` migration gives existing rows the owner value `owner` and null task/step binding. `POST /security/approvals` validates that the task exists, remains approval-eligible, the step exists exactly once, the tool is the requested action, the resource is exact, the payload equals the saved step arguments, and the action still requires approval. The approval hash includes owner + task + step in addition to the exact action/resource/payload. `SecurityAuthority.authorize` forwards context to `verify_and_consume_approval`, which checks every field and then atomically consumes the request.

The desktop agent approval flow now submits task and step IDs. Generic standalone tool approvals remain operation-bound and have no task/step context. Legacy unbound approvals cannot authorize a task-bound step; they fail closed and must be re-requested for that task and step.

**Tests:** `test_task_and_step_bound_approval_rejects_reuse` checks wrong task, wrong step and wrong owner before exact-context success. `test_agent_approval_request_binds_exact_task_and_step` checks route validation and persistence. Existing single-use/replay regressions remain.

### 4. Concurrent enqueue could exceed max_pending — Fixed for SQLite

`JobService.create_agent_execution` initializes security state first, then uses `BEGIN IMMEDIATE` before idempotency lookup, task validation, pending count and insertion. SQLite writer serialization covers the capacity check and insert. Rejected capacity requests roll back; a same-key retry compares the full canonical job input and conflicts if approval IDs differ.

**Test:** `test_concurrent_enqueue_respects_max_pending_one` starts two different task submissions concurrently in a disposable DB; exactly one succeeds and one queued row remains at a limit of one. The test asserts no second job was inserted.

**Limit:** This relies on SQLite. A non-SQLite backend would need an equivalent lock/reservation implementation before use.

### 5. Job read session remained open during handler execution — Fixed for job row

`JobWorker._execute_claimed` copies the small payload, job type, attempt policy and owner/token/generation values, then leaves the session context before invoking the handler. Tool/task checks use short independent sessions and conditional transactions. The heartbeat uses its own session while the handler runs.

**Test:** `test_worker_commits_claim_before_handler_and_drains_on_shutdown` checks no checked-out DB connection is held by the worker at generic handler entry. Agent execution deliberately opens its own session for task/tool operations, but each dispatch fence commits/closes its transaction before the external `_dispatch` call.

### 6. Heartbeat/database exceptions could terminate the worker loop — Fixed with bounded supervision

`JobLeaseFence` catches SQLAlchemy ownership-check failures, marks the fence lost and blocks the next dispatch. The heartbeat loop catches unexpected exceptions and degrades worker health. `JobWorker.run` catches claim/poll/handler errors and retries with capped exponential delay (up to 30 seconds). Startup recovery failure is recorded as degraded and the polling loop still starts. An ownership-uncertain handler cannot continue to another fenced dispatch. `GET /api/v1/jobs/worker/status` exposes a minimal authenticated health snapshot without credentials or exception text.

**Tests:** `test_heartbeat_loss_blocks_handler_and_worker_recovers` verifies injected heartbeat loss blocks a mock action and leaves a safe failed job state; `test_worker_survives_transient_poll_database_error` proves a transient claim error does not terminate the worker and a later poll occurs.

**Limit:** A transient database outage can leave a job running until its lease expires; no side effect is permitted after a fence check cannot verify ownership. Recovery then records uncertain outcome and does not replay production agent jobs.

## Migration and compatibility

`init_db` remains the existing `create_all` plus additive SQLite DDL path. It now adds AgentTask reservation fields, ApprovalRequest owner/task/step fields, and BackgroundJob generation to existing job tables if absent; creates their indexes; and retains state/event triggers. Old approval rows get `owner_id='owner'` and null task/step fields. They continue to work for their original generic operation binding, but do not match task-bound approvals.

Existing synchronous route and response shape remain. Execution is now coordinated by the same task reservation. Old tasks and existing table data are preserved. No full versioned migration framework was added.

## Verification

Final run results:

- Backend full suite: **91 passed**.
- Desktop Vitest: **18 passed across 3 files**.
- Desktop TypeScript check and production build: **passed** (`npm.cmd run build -- --configLoader runner`; 1,590 modules transformed).
- `git diff --check`: passed after final documentation update.

Tests use temporary databases under the workspace due restricted system temp permissions. UI commands use Vite `--configLoader runner` because default config loading cannot read outside the sandbox boundary.

## Remaining risks and scope boundary

- There is an unavoidable TOCTOU interval between the last ownership/security check and an external side effect. Once dispatch starts, neither a job lease nor Emergency Stop can reverse it.
- A crash during an operation can leave an unknown result. Agent jobs are not automatically retried after lease expiry.
- Synchronous-only task crashes have no background startup recovery worker; stale `running` tasks fail closed and are not automatically reserved again.
- Multiple backend processes may execute different jobs concurrently. The database fence prevents duplicate current ownership of a job, but process-global single-job concurrency is not guaranteed.
- Current owner identity is single-owner (`owner`), not multi-user tenancy. Ownership columns prepare explicit scoping but do not create multiple authenticated principals.
- No job cancel/retry API or desktop job progress UI was added. P2.2.3 has not begun.
