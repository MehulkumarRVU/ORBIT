# ORBIT P2.2.2.2 — Independent Verification of Job Engine Remediation

**Review type:** Independent source/test review plus disposable SQLite probes. **Read-only implementation review:** no application source, schema, dependency, or production database was changed. The only workspace changes for this phase are this report and the P2.2 status correction. No commit or push was made.

## Executive result

The remediation closes important authorization and queueing gaps, and the backend and desktop regression suites pass. However, the job engine is **not approved**. A new, reproducible defect in `AgentTaskReservation.assert_owned` prevents normal AgentTask execution: SQLite returns a naive datetime, while the SQLAlchemy in-memory update evaluator compares it to an aware UTC datetime. A disposable direct execution raised `TypeError: can't compare offset-naive and offset-aware datetimes` before tool dispatch. The synchronous path raises from the endpoint; a background job records a generic failure. The tests did not exercise one successfully completed AgentTask through the real orchestrator/reservation/fence path.

This blocks practical use of the engine and means the claimed synchronous/background coordination has not been verified end to end. The first lease-fencing fix itself is effective at the tool boundary for cooperative handlers, subject to the unavoidable final check-to-side-effect race.

## Verification methodology

- Read the four required audit/implementation documents and inspected the current worker, fence, task reservation, orchestrator, tool registry, approval authority, Emergency Stop, queue service, database initialization, models, API routes, and tests.
- Ran the complete backend suite and desktop Vitest suite from this worktree.
- Ran TypeScript checking through the desktop production build.
- Used disposable SQLite databases under `backend/.test-tmp` for probes. Removed the temporary directory afterward. No configured application database was opened for these probes.
- Repeated the `max_pending=1` concurrent enqueue test five times.
- Ran two separate OS processes against one disposable SQLite queue row, synchronized before claim.
- Probed the second `ToolRegistry` fence check, approval mismatches and legacy approval behavior, and Emergency Stop during a blocked running handler.
- Inspected test assertions rather than treating HTTP success as proof of execution. No external tool side effect was allowed; dispatches were mocked where relevant.

## Original six findings

### 1. Lease fencing — Fixed at new dispatch boundaries; residual race remains

`JobWorker._claim_one` atomically writes running state, worker token, lease, and incremented `ownership_generation`. `JobLeaseFence.assert_owned` checks owner, state, token, generation, and lease expiry with a conditional update. Completion also requires the current token and generation. `ToolRegistry.execute` calls the fence before authorization and again immediately before `_dispatch`; the orchestrator checks the task reservation at step boundaries and provides that check to the registry.

Independent results:

- Existing `test_old_fencing_generation_cannot_complete_new_lease` rejects an old token/generation update after a later claim.
- Existing `test_stale_worker_fence_blocks_dispatch_after_lease_recovery` is a cooperative-handler test: after recovery, the handler explicitly calls the fence before its simulated dispatch, which is blocked.
- The existing test named `test_tool_registry_checks_fence_immediately_before_dispatch` is weaker than its name: its fence always raises, so it fails on the **first pre-authorization call** and does not reach the second call. An additional disposable probe allowed the first call and raised on the second; the registry made two checks and `_dispatch` was not called.
- Two separate worker processes contended for one temporary SQLite job. Exactly one returned a claim (generation 1); the other returned no claim.
- The heartbeat-loss regression injects a lost fence rather than causing a real SQL/SQLite heartbeat failure. The source catches SQLAlchemy ownership errors and marks the fence lost; an uncertain fence prevents the next cooperative dispatch.

An expired lease cannot revoke an operation that has already crossed `_dispatch`. Emergency Stop or lease loss can happen after the final database check and before an OS/provider side effect starts. That interval cannot be removed by a SQLite transaction. **No exactly-once or rollback guarantee is established.**

### 2. Shared AgentTask reservation — Partially fixed; end-to-end execution is blocked

Both the synchronous execute route and background handler call `AgentOrchestrator.execute`, which uses the shared conditional reservation in `task_reservation.py`. The reservation binds owner, token, generation, running state, and expiration. Release matches the token and generation, so an older release does not clear a different current reservation. Expired `running` reservations are not automatically taken over, which is a safe fail-closed policy for uncertain side effects.

**New confirmed blocker:** `AgentTaskReservation.assert_owned` executes an ORM `UPDATE` whose WHERE criteria compare `execution_lease_expires_at > now`. With a SQLite-loaded `AgentTask`, the stored value is timezone-naive while `now` is timezone-aware. SQLAlchemy’s default in-memory synchronization evaluator raises `TypeError: can't compare offset-naive and offset-aware datetimes`. The method only catches `SQLAlchemyError`, so this TypeError escapes. In a fresh disposable DB, a normal planned task with a green `get_time` step failed at the first ownership assertion before dispatch. The same path used by `_execute_agent_task` therefore cannot complete an ordinary background task; its worker outcome is failed with classification `TypeError`. The synchronous route also propagates the error rather than returning a completed task.

The test named `test_synchronous_and_background_paths_share_task_reservation` only reserves once and confirms a second direct reservation loses; it does not race the real synchronous route and worker or complete either path. The stale-release test manually changes the old task back to `planned` before creating a newer reservation; normal lease expiry leaves the row `running` and cannot be reclaimed. No two-process AgentTask reservation test or process-crash test exists. Until the datetime defect is corrected and a real successful AgentTask execution is tested, this finding is **not independently verified as fixed**.

### 3. Approval binding — Fixed and independently verified for task-bound approvals

Bound approval verification checks owner, task ID, step ID, exact normalized action, resource, canonical payload, and the bound hash. The API route also validates that the task/step exists and that the request matches the saved step. Approval consumption is atomic and single use.

A disposable SQLite probe independently rejected changed action, resource, payload, owner, task, and step. The existing `test_task_and_step_bound_approval_rejects_reuse` covers cross-owner, cross-task, and cross-step reuse and then exact-context success. The API regression validates request binding and rejects a wrong step.

Legacy migrated rows receive owner `owner` but null task/step IDs. A disposable legacy unbound approval could not authorize a task-bound context; it remains usable only for its original exact generic operation binding. That behavior is consistent with the migration notes. The public API’s task-bound flow requires both task and step IDs; generic approvals remain operation-bound by design. Current owner scoping remains the application’s single-owner model, not multi-user tenancy.

### 4. Queue capacity — Fixed and repeatedly verified for SQLite

`JobService.create_agent_execution` starts `BEGIN IMMEDIATE` before its idempotency lookup, capacity count, and insert. Five independent runs of `test_concurrent_enqueue_respects_max_pending_one` each returned one accepted and one rejected request with exactly one queued job. The rejected request did not leave a second job. The test creates both AgentTask rows before enqueue, so it establishes no partial job insertion, not rollback of task creation that occurred before the call.

The separate-process claim probe confirmed claim exclusivity but did not run a separate-process enqueue-cap race. The serialized SQLite write transaction is the implementation mechanism. This guarantee is SQLite-specific.

### 5. Database sessions — Partially fixed

`JobWorker._execute_claimed` copies the job fields and exits its read session before invoking the handler. `test_worker_commits_claim_before_handler_and_drains_on_shutdown` confirms the pool has zero checked-out connections at generic handler entry.

The production `_execute_agent_task` handler then opens a session and keeps that `Session` context around the complete `AgentOrchestrator.execute` call. Its ownership checks commit short transactions, so a database connection is returned before dispatch; however, the session object itself remains open across the handler/side-effect interval. The generic handler test does not exercise this path, and the real task probe stops at the reservation TypeError before dispatch. The implementation avoids the original long-lived job-row read transaction, but does not establish that every handler session is closed during external work. Treat the original concern as **partially fixed**, with session-lifecycle evidence incomplete.

### 6. Worker resilience — Partially fixed; exception paths are mostly code-reviewed, not fully exercised

The polling loop catches errors, marks health degraded, applies capped backoff, and continues. `JobLeaseFence` fails closed on SQLAlchemy ownership-check errors. The heartbeat loop catches errors, marks the fence lost, and returns. Existing regressions show a mocked lost fence blocks the handler and a transient mocked claim error is followed by another poll.

The tests do not inject an actual SQLite/SQLAlchemy heartbeat failure, observe the health snapshot during degraded/recovered transitions, or assert that a task’s real dispatch is blocked after an actual database outage. The poll test ends after the worker has recovered and stopped, then checks `last_error == ""`; it proves a later poll happened but not the intermediate health state. The code path appears to continue safely, but this finding is **partially fixed pending real failure-path assertions**.

## Emergency Stop verification

| Scenario | Result |
|---|---|
| Enqueue while already stopped | Existing `test_emergency_stop_blocks_new_job_enqueue` rejects it through `SecurityAuthority`. |
| Stop while queued | Existing regression cancels the queued job; subsequent claim returns none. |
| Stop while handler is running, before its next cooperative dispatch | Additional disposable probe activated Stop while a handler was blocked. Stop changed the job to `cancelled`; after release, the real job fence rejected the next dispatch and the simulated side-effect list remained empty. |
| Stop during approval validation | No synchronized regression test. By source flow, Stop cancels pending/approved requests and serializes against approval consumption. If approval consumption wins first, the second tool fence checks the task and job reservation before dispatch. A race still remains after that second fence succeeds. This ordering is code-reviewed, not stress-tested. |
| Worker start/restart while Stop persists | Normal Stop cancels queued/retry-wait/running jobs, so they are not claimable. The queued cancellation test verifies the underlying claim behavior, but there is no dedicated worker restart test with persisted stopped state. `SecurityAuthority` is checked again by the production task path. |

**Residual race:** Stop can commit after the last successful fence/authorization check and before the external operation begins. Once an operation is already inside the external call, Stop cannot undo it. Stop and enqueue use SQLite writes; `BEGIN IMMEDIATE` makes enqueue observe a committed Stop or lets Stop cancel an already committed queued job. No dedicated race stress test covers that ordering.

## Migration and compatibility

- `init_db` still uses `Base.metadata.create_all` plus additive SQLite DDL. The tests create disposable legacy-shaped `agent_tasks` and `approval_requests` tables, preserve a task row, and confirm new reservation/approval columns and job tables are present. This is a skeletal compatibility probe, not a byte-for-byte copy of a deployed prior database.
- `create_all` creates the job table and declared unique/claim indexes on first creation. `init_db` adds reservation/approval indexes and installs `IF NOT EXISTS` state and event triggers. There is no general versioned migration framework and no repair path for a partially created/malformed pre-existing `background_jobs` table.
- The independent disposable schema inspection found the owner/idempotency and active-resource unique indexes, state-transition trigger, and event update/delete triggers after initialization. The automated event test checks UPDATE rejection only; DELETE and every invalid transition are not directly asserted by that test.
- Legacy approval bindings stay null and fail when a task-bound context is supplied. Generic operation-level use remains possible when its original exact action/resource/payload hash is valid.
- The synchronous endpoint remains registered with its original response model and route. Reservation contention returns the current running task, as tested. **Actual successful synchronous execution compatibility is not preserved in practice until the newly found reservation TypeError is fixed.**
- The existing approval-creation API regression confirms exact task/step binding is persisted, but it does not approve and run a full background sensitive task. Approval checks themselves are independently exercised at `SecurityAuthority` level.

## Test quality and actual results

Automated suites run in this review:

- Backend: `python -m pytest -q -p no:cacheprovider --basetemp=.test-tmp` — **91 passed**.
- Desktop: `npm.cmd test -- --configLoader runner` — **18 passed across 3 files**.
- TypeScript and production frontend build: `npm.cmd run build -- --configLoader runner` — **passed**, including `tsc` and Vite build (1,590 modules transformed).
- Queue cap: `test_concurrent_enqueue_respects_max_pending_one` repeated five times — **5/5 passed**.
- Two-process claim probe — **1 winner, 1 no-claim**, both child processes exited successfully.
- Tool boundary probe — first fence passed, second fence failed, `_dispatch` calls **0**.
- Approval probe — six exact action/resource/payload/owner/task/step mismatches rejected; task-bound legacy use rejected; generic legacy exact-operation use allowed.
- Stop-running probe — job remained cancelled and no later simulated dispatch occurred.
- Real AgentTask execution probe — **failed before dispatch** with the naive/aware datetime TypeError described above.

Test coverage weaknesses that matter to approval:

- No successful full AgentTask execution test; this gap concealed the reservation TypeError.
- No real two-process AgentTask reservation race, process-kill/crash test, or reservation-expiry/restart lifecycle test.
- The named registry dispatch-fence test only raises on the initial fence call; the separate probe covered the second call, but that interleaving should be an automated regression.
- No Stop-during-approval-validation race test or worker-restart-while-stopped test.
- Heartbeat/database failure coverage uses monkeypatches and does not verify actual SQLite failure plus health transition/recovery.
- No end-to-end approved sensitive background job test verifies owner/task/step approval all the way through worker dispatch.
- Migration tests use minimal legacy schemas and do not prove compatibility against a captured full prior schema/database. Trigger DELETE and full transition matrix are not comprehensively asserted.

## Security assessment and residual risks

The worker still has a fixed job type and reaches tools through `AgentOrchestrator`, `ToolRegistry`, and `SecurityAuthority`. Queue input cannot select a shell command or arbitrary handler. Owner/job filters, task-bound approvals, daily policy checks, audit writes, and Stop enforcement remain present. No cloud path or unrestricted dispatch was introduced in the reviewed implementation.

The main release blocker is execution availability/correctness: the shared reservation’s datetime comparison prevents normal task execution. Further residual risks are:

- Check-to-side-effect TOCTOU at the tool boundary and non-revocable operations already dispatched.
- Uncertain result after process loss during an external operation; production agent jobs correctly avoid blind replay.
- Expired AgentTask reservations remain fail-closed and require manual/new-task recovery; no reconciliation endpoint exists.
- Multiple backend processes can execute different jobs at once; only duplicate claim of one job is fenced.
- SQLite triggers and local audit files are not tamper-proof against a host administrator.
- Owner identity remains a single-owner constant; it is not a multi-user tenancy implementation.
- Stale/partial database migration repair and production upgrade from a complete prior database have not been exercised.

## Required fixes and approval recommendation

**Recommendation: Do not approve P2.2.2.2 yet.** No implementation changes were made during this review.

Before re-review, fix and regress the reservation datetime failure, then add a full successful green AgentTask run through both synchronous and background paths. Also strengthen tests for the actual second dispatch fence, real/mocked SQLAlchemy heartbeat failure with observed health transition, Stop during approval validation/restart while stopped, migration triggers, and stale reservation behavior. Keep the unavoidable final side-effect race and uncertain external outcomes documented; do not claim exactly-once behavior.

P2.2.3 remains unauthorized and must not start until a remediation is independently reviewed and approved.

## P2.2.2.3 remediation addendum

The prior review’s runtime finding was addressed in a separate implementation phase. `UTCDateTime` now normalizes reservation lease values to UTC at bind time and restores timezone-aware UTC values at result load. For SQLite it persists the same naive UTC wall-clock format used by the existing `DATETIME` column, so no schema or migration change is required. A real worker execution test exposed an additional lifecycle issue: the worker performs a final job-fence check after the orchestrator has released its task reservation. The orchestrator now detaches the task-reservation callback after the last task step and before reservation release; the worker’s final job fence remains active.

P2.2.2.3 added real synchronous API and background AgentTask execution tests with mocked tool dispatch. It also added reservation expiry/staleness, stale release, actual injected SQLAlchemy heartbeat failure, polling failure and recovery health-state, tool second-fence, and closed worker read-session coverage. The complete suite results and implementation details are recorded in [P2.2.2.3 Runtime Remediation](P2_2_2_3_RUNTIME_REMEDIATION.md). This addendum records implementation and test evidence; it is **not independent approval**. P2.2.2 remains unapproved pending the requested independent review, and P2.2.3 remains unauthorized.
