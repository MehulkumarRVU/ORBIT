# ORBIT P2.2.2 — Adversarial Implementation Review

**Review type:** Read-only source review plus disposable SQLite experiment. No application source, schema, dependencies, or production database were modified. No commit or push was made.

## Executive result

The single-statement conditional claim prevents two fresh workers from both claiming the same queued row. However, the implementation is **not ready for approval** because an expired lease does not fence the old worker from continuing its handler and initiating later side effects. A disposable database probe confirmed that recovery changes the job to failed, after which the old handler still performs its simulated side effect. The worker does not check the lease token between agent steps or immediately before each consequential tool dispatch.

The retained synchronous execute endpoint can also execute the same AgentTask independently of a queued job. The active-job unique index only constrains background job rows; the orchestrator does not reject a task already queued/running/completed, and the synchronous endpoint does not check for a matching job.

## Verified implementation behavior

### Atomicity and concurrency

- JobWorker._claim_one uses one conditional SQLite UPDATE with a due-job scalar subquery and state predicates, then commits before handler invocation. SQLite serializes writers; once one claimant changes the row to running, another fresh claimant no longer matches that row.
- The claim carries a UUID-bearing worker_token. uq_background_jobs_owner_idempotency makes owner/key pairs unique. uq_background_jobs_active_resource is a partial unique index for the same owner/job/resource in queued, running or retry_wait.
- JobService catches IntegrityError, rolls back, and returns an existing job for a same-key/same-resource collision. A different key for the same active task gets a conflict.
- Existing tests race two worker instances in threads over one row and observe one winner. They do not use separate OS processes.
- **Same-row conclusion:** Two fresh workers do not both claim the same queued row through the normal claim path. For the only production job handler, an expired non-retry-safe job is failed, so another worker does not reclaim that row. The generic retry-safe recovery branch can set an expired running row to retry_wait; if its old handler is still alive, another worker can claim and overlap it. Agent-task jobs currently set retry_safe false.
- The queue cap is a count-then-insert check rather than an atomic reservation. Concurrent creates for different tasks can exceed max_pending by the number of racing requests.

### Lease and stale-worker safety

- Claim sets lease expiry, worker token, attempt count and running state in one update. Heartbeats run every max(1 second, lease_seconds / 3) while a handler runs.
- _execute_claimed checks state and token once before invoking the handler and again before committing the outcome. It does not pass a fencing context into AgentOrchestrator.execute or check job state/token between steps.
- If heartbeat sees a changed token/state it returns without signaling the handler. A heartbeat database exception is not used to fail closed. The handler can continue after losing its lease.
- Expired-lease recovery runs during JobWorker.start, not continuously. It may mark a current agent job failed and clear its token; this cannot stop the old handler thread. The old worker’s final result write is rejected, but side effects already initiated remain possible.
- **Disposable experiment:** A temporary SQLite database and injected blocking handler were used. While blocked, the probe expired its lease and ran recovery. Recovery changed the row to failed. Releasing the handler then recorded its simulated side effect, while job state remained failed. Output showed state_after_recovery='failed', final_state='failed', and side_effects=['operation initiated after lease recovery']. The production database was not used.
- **Critical answer:** Yes. A worker whose lease has expired can continue initiating actions. Lease ownership is not verified immediately before every consequential side effect. SecurityAuthority still checks policy and Emergency Stop per tool, but it does not know the job lease.

### Approval and security

- The enqueue request only accepts task_id and approval_ids. The worker type is fixed to agent_task_execution; no tool name, command, Python expression, executable or handler selector is accepted.
- Worker dispatch invokes AgentOrchestrator.execute. ToolRegistry remains the allowlist and SecurityAuthority boundary. Approval is checked and consumed at the tool call; a job state or caller boolean does not approve an action. Daily policy remains in the existing security/tool path.
- Enqueue checks agent_runtime through SecurityAuthority; AgentOrchestrator checks again at execution. Emergency Stop cancels queued and retry-wait jobs. Running work is not forcibly terminated.
- ApprovalRequest has requested_by but no owner field. JobService currently uses the stable owner ID owner because ORBIT supports one owner. Approval consumption does not compare approval owner to job owner. This is compatible with current single-owner mode, not a multi-user boundary.
- Approval is bound to exact action/resource/payload and single-use, but not to AgentTask ID or step ID. AgentOrchestrator passes tool:{tool} and tool arguments. An approval from another task with identical operation data can be consumed by this task. The operation remains constrained, but user intent is not task-bound.
- Reusing the same idempotency key for the same task with different approval IDs returns the prior job without comparing the stored input. It does not replace the original approvals or bypass checks, but reports success for a payload that was not accepted.

### Emergency Stop races

- **Queued:** Stop changes queued/retry_wait jobs to cancelled; subsequent claims no longer match.
- **Running/between steps:** Stop persists global stopped state and cancels AgentTask rows. The orchestrator and each tool check SecurityAuthority, so later steps are blocked. An in-flight OS/provider call cannot be undone.
- **Authorization-to-dispatch window:** ToolRegistry authorizes, returns from SecurityAuthority, then dispatches. Stop can commit between these operations, and the already-authorized call may still start. This race exists at the synchronous external side-effect boundary.
- **Enqueue overlap:** If Stop commits after enqueue authorization but before insertion commits, SQLite serialization should cause either enqueue-first then Stop cancels it, or a stale WAL reader fails to upgrade and enqueue fails. The API does not catch SQLite OperationalError here, so safe rejection may surface as HTTP 500. No race test exists.
- **Restart while stopped:** Normally Stop already cancelled queued rows. If a row remains due to unusual crash/manual DB state, worker can claim it, but AgentOrchestrator checks persisted Stop before tool dispatch. This worker-restart path has no dedicated test.

### Persistence, lifecycle and migration

- Service checks and SQLite trigger enforce queued → running/cancelled, running → retry_wait/succeeded/failed/cancelled, and retry_wait → running/failed/cancelled. Terminal states cannot be reopened.
- Capped exponential backoff with jitter is implemented. A retry requires a retryable JobExecutionError and retry_safe=true. Production agent jobs always use retry_safe=false.
- Startup recovery processes at most 100 expired rows once during startup. Later expired rows wait for another process start. There is no periodic recovery loop.
- BackgroundJobEvent has update/delete protection triggers. Test coverage checks UPDATE rejection, not DELETE. Direct DB administrators can still alter the DB or triggers.
- _execute_claimed loads the job and invokes its handler before leaving the same SQLAlchemy session context. The read transaction spans the full handler/agent execution. WAL readers can pin frames and delay checkpoint cleanup.
- stop(timeout) logs after timeout, then awaits the worker indefinitely. This is an honest drain policy but not a hard shutdown bound.
- init_db uses Base.metadata.create_all and installs triggers. A disposable legacy-schema test verifies a pre-existing AgentTask row survives and new tables appear. Existing AgentTask rows/columns are not rewritten. The legacy synchronous endpoint remains registered.
- create_all does not repair indexes on an already-existing table. If background_jobs exists but uq_background_jobs_active_resource is missing, this startup code will not recreate it. A normal first upgrade from the prior schema creates the table and index together; partial/older job schema repair is not covered.

## Findings and severity

### High — expired lease does not fence a running handler

**Evidence:** backend/app/jobs/worker.py methods _heartbeat, recover_expired_leases and _execute_claimed; backend/app/agents/orchestrator.py AgentOrchestrator.execute; backend/app/tools/registry.py ToolRegistry.execute.

**Impact:** Recovery can mark a job failed while the stale worker continues later task steps. Job state and actual effects diverge.

**Reproduction:** The disposable probe above held a handler open, expired its lease, ran recovery, and released it. The simulated operation ran after the job became failed.

**Required before approval:** Pass a revocable execution context/fencing check tied to job ID, token, running state and non-expired lease to the execution path. Check it immediately before every tool dispatch and stop the task on lease loss. Surface heartbeat/ownership failure to the handler.

### Medium — same task can run through queued and synchronous paths

**Evidence:** backend/app/api/v1/tools_and_agents.py create_job and execute_agent_task; backend/app/jobs/service.py create_agent_execution; AgentOrchestrator.execute only short-circuits cancelled status.

**Impact:** A queued job does not reserve AgentTask state atomically. The legacy synchronous endpoint can execute the same task while the worker also executes it; repeated synchronous calls can re-enter running/completed tasks. Existing single-use approval limits repeated sensitive operations, but green steps and task state can race.

**Reproduction:** Create a planned task, enqueue it, then call /agent/tasks/{id}/execute before the worker claims it. The sync route does not check active jobs or atomically claim task state. The worker later invokes the same task. A synchronized tool spy can observe both calls.

**Required before approval:** Atomically reserve task execution across both paths, or make synchronous execution reject/coordinate with an active job and make orchestrator reject re-entry from running/terminal states.

### Medium — approval is operation-bound, not task-bound

**Evidence:** AgentOrchestrator.execute sends tool:{tool} and tool arguments; verify_and_consume_approval checks that exact operation, resource and payload. Task/step ID and owner are absent from the binding.

**Impact:** A single-use approval for identical operation data can be consumed by another task. This does not broaden the action and current auth is single-owner, but it does not establish approval for the exact task.

**Reproduction:** Create two tasks with the same sensitive tool and arguments. Approve the first task’s action, then supply that approval ID to the second task. Tool action/resource/payload match, so the approval verifier cannot distinguish the tasks.

**Required before approval:** Bind approvals to task and step IDs, and bind owner if tenancy expands, or explicitly accept operation-level semantics.

### Medium — pending cap is not atomic

**Evidence:** JobService.create_agent_execution counts pending jobs before inserting; different task keys have no shared reservation row or atomic capacity update.

**Impact:** Concurrent creates can exceed max_pending.

**Reproduction:** In a disposable SQLite DB, set max_pending=1, create two distinct planned tasks, and synchronize two service calls immediately before their background_jobs INSERT statements. Both calls observed zero queued rows and committed; the resulting queue count was 2 with configured_max_pending=1.

**Required before approval:** If this setting is promised as a hard resource bound, make admission an atomic reservation.

### Medium — handler keeps a DB read transaction open

The job load session stays open around handler execution. Close it after copying validated input/token and before inference/tool work to meet the short-transaction requirement and avoid WAL checkpoint pinning.

### Medium — heartbeat failure can kill the worker loop

Heartbeat exceptions propagate when process_once awaits the heartbeat task; run does not supervise/catch process_once errors. The only worker task can stop with a claimed job still running until a later startup recovery. Fail closed on lost lease and supervise/restart polling safely.

### Low — shutdown timeout is not a hard limit

After the configured wait, stop warns and then waits indefinitely. Document it as a drain warning or define a bounded shutdown policy without falsely claiming side effects were stopped.

### Low — idempotency replay ignores changed payload

Same owner/key/task with different approval IDs returns the original job. No new payload executes, but the API should reject an idempotency-key payload mismatch rather than report accepted.

## Test quality and gaps

The added tests cover persistence/idempotency, active task conflict, legal service transitions, two-thread claim, manually expired lease recovery, retry cap/backoff, owner filtering at service level, Stop cancellation/enqueue refusal, missing approval, short worker drain, event UPDATE rejection, partial legacy migration, API repeat submission and an unauthenticated request.

Missing or incomplete coverage:

- Separate-process claim/enqueue and concurrent admission-cap tests.
- Stale handler continuing after lease loss; the disposable experiment in this review confirms it, but it is not an automated regression.
- Worker/legacy synchronous endpoint collision and re-entry of running/completed AgentTask.
- Actual approved, mismatched, cross-task and cross-owner approval cases on the job path. Existing worker approval coverage only supplies no IDs.
- Stop races during a running step, between authorization and dispatch, during enqueue, and restart while Stop is active.
- Real subprocess crash; current lease recovery test edits a timestamp and calls recovery in-process.
- Heartbeat loss/SQLite busy and worker-loop supervision tests.
- Long-running shutdown timeout behavior.
- Migration assertions for index definitions, trigger DELETE protection, missing-index repair, and a complete previous-schema database.
- Event DELETE rejection and rollback behavior.
- Retry-safe recovery overlapping a still-running stale handler.

## Required fixes before approval

1. Fence each action with current job ownership/lease and stop execution when ownership is lost.
2. Prevent duplicate execution of an AgentTask across the worker and legacy synchronous endpoint.
3. Bind sensitive approvals to task/step or explicitly accept and document operation-level approval.
4. Close the job read transaction before the handler starts.
5. Supervise heartbeat/database errors and prevent a worker with uncertain ownership from dispatching.
6. Make max_pending atomic if it is a hard bound.
7. Add regression tests for stale worker, sync/worker collision, approved/mismatched/cross-task approval, concurrent enqueue, Stop races, multi-process claim, and subprocess crash recovery.

## Residual risks

- Stop can commit after the final authorization check but before an arbitrary OS side effect begins; a database transaction cannot atomically include that side effect.
- A crash after an external operation starts but before outcome commit leaves an uncertain result. The implementation can avoid blind replay, but cannot prove whether every operation completed.
- SQLite is single-host and serializes writes. Multiple backend processes may run different jobs concurrently.
- SQLite triggers/audit are not tamper-proof against a host administrator with DB-file access.
- Owner scoping is currently single-owner; multi-user identity requires task and approval ownership migration.

## Status recommendation

P2.2.2 should remain **implemented but not approved** until the lease-fencing and same-task execution findings are addressed and task/step approval binding is strengthened or explicitly accepted. This review does not authorize fixes or P2.2.3.
