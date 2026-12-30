# ORBIT P2.2.2.4 — Final Independent Verification of Persistent Job Engine

**Review type:** Read-only independent verification with isolated SQLite experiments. No application source, database schema, dependency, or production database was modified. No commit or push was made. P2.2.3 was not started.

## Executive result and approval recommendation

The P2.2.2.3 datetime fix and task-fence lifetime fix both work in the real execution paths. A real synchronous API request completed an AgentTask with a mocked tool dispatch. A real SQLite worker completed both one-step and two-step tasks, released reservations, and committed successful job state. Stale job generations and lost leases did not overwrite newer state or produce a successful job result. Stop blocked a cooperative next dispatch.

**Recommendation: conditional approval of the P2.2.2 foundation for the documented single-process SQLite deployment.** The one remaining operational constraint is that startup recovery processes at most 100 expired jobs once. A disposable probe with 101 expired running rows recovered 100 and left one running row. If ORBIT requires recovery of more than 100 stale jobs in one startup or supports multiple concurrent backend workers as a guaranteed deployment mode, recovery must be made iterative before approval. With the current intended one-process/one-worker use, this is a documented bounded recovery limitation. This recommendation does not authorize P2.2.3.

## Methodology

- Read the six requested audit, implementation, and remediation documents and independently inspected the SQLAlchemy type adapter, task reservation, orchestrator, job fence, worker, API, security paths, and tests.
- Re-ran the complete backend and desktop suites, plus the TypeScript check and production build.
- Used disposable file-backed SQLite databases under `backend/.test-tmp`; no configured application database was accessed.
- Exercised the real `/agent/tasks/{id}/execute` API, real `AgentOrchestrator`, real `AgentTaskReservation`, real `JobService`, and real `JobWorker`. Only `ToolRegistry._dispatch` was replaced with an in-process test callback; no OS application, cloud provider, or other external side effect ran.
- Ran independent probes for UTC offset normalization and old SQLite-format reads, two-step background completion, worker completion after lease recovery, Emergency Stop during execution, and event/transition triggers.
- Inspected test assertions and state after execution rather than treating a successful HTTP response alone as proof.

## UTC persistence verification

`UTCDateTime` in `backend/app/models/entities.py` normalizes values to UTC on bind and restores timezone-aware UTC on result load. For SQLite it writes the UTC wall-clock value without an offset, matching the existing SQLite `DATETIME` representation. Other SQLAlchemy dialects receive aware UTC values.

Disposable database results:

- Bound an aware timestamp at UTC+05:30; SQLAlchemy reloaded it as the equivalent aware UTC timestamp, six hours earlier.
- Inspected raw SQLite storage; the value was the expected UTC wall-clock string, with no local offset conversion.
- Inserted an old-format naive UTC `DATETIME` value directly, then loaded it through the mapped model; it returned as aware UTC with the same instant.
- Called `AgentTaskReservation.assert_owned` after reserve and after reload; the ORM update evaluator completed, and lease renewal worked.
- Set the lease to a past UTC instant; ownership assertion rejected it, and the expired `running` reservation was not reclaimed.
- Successful synchronous and background paths cleared the reservation on release.

The underlying column remains SQLite `DATETIME`; no schema migration, data rewrite, or local-time conversion was observed.

## Real execution results

### Synchronous API path

`test_sync_agent_endpoint_completes_real_task_with_mocked_dispatch` called the real authenticated loopback API route. The route entered the real orchestrator and reservation logic, executed an allowlisted `get_time` step through `ToolRegistry` and `SecurityAuthority`, and returned HTTP 200 with task status `completed`. The mocked dispatch ran once. A separate orchestrator-level test verifies that reservation owner/token/lease fields are cleared.

### Background worker path

`test_real_background_agent_task_completes_with_closed_db_connection_at_dispatch` used real enqueue, claim, `JobLeaseFence`, orchestrator, reservation, tool registry, and job completion paths. The job ended `succeeded`, the task ended `completed`, reservation fields were cleared, and one mocked tool dispatch occurred. The SQLAlchemy pool had zero checked-out connections at dispatch.

An additional isolated probe ran a two-step AgentTask (`get_time`, then `system_status`) through `JobWorker.process_once`. Both steps completed in order; the task was `completed`, the job was `succeeded`, and reservation fields were cleared. This confirms the final-step behavior with more than one tool step.

## Fence and reservation assessment

### Job lease and stale generation

- `JobLeaseFence.assert_owned` conditionally renews only a running row matching job ID, owner, worker token, ownership generation, and non-expired lease. It marks the fence lost on SQLAlchemy ownership-check failure or mismatch.
- `ToolRegistry.execute` invokes the fence before authorization and again after authorization immediately before `_dispatch`. The regression now allows the first call and fails the second; the dispatch spy stays empty.
- `JobWorker._execute_claimed` checks the fence after the handler and conditionally writes terminal state only for the same running token/generation and an unexpired lease.
- An isolated worker handler was held until lease recovery failed the job, then returned normally. The worker did not mark the job succeeded. Existing `test_old_fencing_generation_cannot_complete_new_lease` rejects an old token/generation update after a newer claim.

**Conclusion:** a stale worker cannot commit a successful job result through the normal fenced completion path. A side effect already dispatched before ownership loss cannot be revoked.

### Task fence detachment and reservation release

The orchestrator checks task reservation ownership at task boundaries and passes that check through `ToolRegistry` before each tool dispatch. It detaches the task callback only in `finally`, after the task loop/result commit and before `release_agent_task`. At detachment time, the old reservation remains present and the task is already terminal or otherwise exiting; no subsequent task step or tool dispatch occurs in that invocation. A competing execution still cannot reserve a `running` task during the short detach-to-release interval, and terminal tasks are not reservable.

Reservation release updates only a row matching the old owner, token, and generation. The stale-release test and an independent execution probe confirm an old reservation cannot clear a newer token/generation. The direct overlap probe held a background dispatch open while invoking synchronous execution on the same task: the synchronous call returned the current `running` task, only one tool dispatch occurred, and the background task/job completed.

### Cancellation and Emergency Stop

Stop while queued cancels the job and makes it unclaimable. An isolated running-handler probe activated Stop while the handler was blocked; after release, the job fence rejected the cooperative next dispatch, the job remained `cancelled`, and the simulated side-effect list stayed empty. Emergency Stop also cancels task rows and outstanding approvals. A final check-to-operation race remains: Stop can occur after the last successful fence check and before an external action starts. An operation already inside an OS/provider call may finish.

## Original adversarial findings

| Original finding | Final disposition | Independent evidence |
|---|---|---|
| Stale worker can initiate a later tool dispatch after lease loss | **Fixed for cooperative future dispatches; external race remains.** | Second tool fence test; lease-recovery probe; old-generation update test; terminal update includes token/generation/lease predicates. A dispatch already started cannot be revoked. |
| Synchronous and background execution can overlap on one AgentTask | **Fixed for the shared reservation paths.** | Concurrent background/synchronous probe returned `running` to the second caller and recorded one dispatch; atomic reservation winner and stale-release tests pass. |
| Approval can be reused across task/step or altered operation | **Fixed for task-bound approvals.** | `test_task_and_step_bound_approval_rejects_reuse` covers wrong owner/task/step; approval verifier also checks exact action/resource/payload/hash and consumes atomically. Legacy unbound approvals cannot authorize task-bound contexts. |
| Concurrent enqueue exceeds `max_pending` | **Fixed for SQLite.** | `BEGIN IMMEDIATE` covers capacity count and insert; full suite includes concurrent capacity regression; prior independent phase repeated it five times successfully. This is SQLite-specific. |
| Worker job-read session remains open during handler | **Fixed for the job snapshot transaction/session.** | `_execute_claimed` exits its session before handler invocation; tracked-session test verifies closure during a blocked handler. The real AgentTask path also observed zero checked-out connections at dispatch. Its orchestrator Session object remains in scope but holds no active database connection/read transaction at dispatch. |
| Heartbeat/poll failures terminate worker or allow uncertain dispatch | **Fixed for tested failure paths.** | Injected SQLAlchemy heartbeat `OperationalError` marks the fence lost and blocks the next dispatch; SQLAlchemy polling failure degrades health and a later successful poll restores healthy state. Agent tasks are not blindly retried. |

## Security and lifecycle review

- **SecurityAuthority and tool dispatch:** Worker accepts only the fixed `agent_task_execution` job type and dispatches through `AgentOrchestrator` and `ToolRegistry`. The worker payload cannot select shell/Python or an arbitrary tool handler. Current policy and Emergency Stop are rechecked at execution time.
- **ApprovalRequest:** Task approvals bind owner, task ID, step ID, action, resource, payload and hash. Consumption is single-use. Existing tests cover cross-owner/task/step and mismatch rejection. Generic standalone approvals remain operation-bound.
- **DailyPolicyLimit:** Existing atomic quota enforcement remains in `SecurityAuthority`; the complete suite includes concurrent quota coverage. Quotas are checked at tool execution, not treated as enqueue authorization.
- **Owner isolation and idempotency:** Job service/API filters by owner; unknown or other-owner jobs are not returned. Owner/key uniqueness and canonical input equality protect duplicate enqueue. The current owner identity is single-owner (`owner`), not multi-user tenancy.
- **State transitions:** Application checks and SQLite trigger reject invalid state transitions and terminal requeue. A raw disposable DB probe confirmed terminal `succeeded → queued` was blocked.
- **Append-only event history:** Disposable raw SQL `UPDATE` and `DELETE` attempts against `background_job_events` were both blocked by triggers.
- **Startup recovery:** Recovery is bounded to 100 expired rows per startup call. A disposable test with 101 expired rows recovered 100 and left one `running`. Since it runs once on startup, an excess row stays unclaimable until another backend start. This is the remaining operational limitation in the conditional approval recommendation.
- **Graceful shutdown and retry:** Existing tests cover worker draining. Shutdown stops claims and waits for in-flight work; the timeout is a warning threshold, not a hard cancellation bound. Agent-task jobs remain non-retryable after uncertain outcomes. Retry backoff is bounded for handlers explicitly marked retry-safe.
- **Persistence and migration:** The UTC adapter changes Python result handling only; the SQLite storage form and existing column schema remain compatible. Full prior-database migration is not repeated here; earlier disposable legacy-schema tests remain the evidence for additive startup migration.

## Test results

- Complete backend suite: **98 passed** (`python -m pytest -q -p no:cacheprovider --basetemp=.test-tmp`, run from `backend`).
- Relevant independent targeted set: **14 passed**, covering sync/background execution, UTC and reservation expiry/staleness, stale generations, Emergency Stop, session lifetime, heartbeat/poll recovery, approval binding and daily policy concurrency.
- Desktop Vitest: **18 passed across 3 files** (`npm.cmd test -- --configLoader runner`).
- TypeScript and production frontend build: **passed** (`npm.cmd run build -- --configLoader runner`; 1,590 modules transformed).
- `git diff --check`: **passed** after report and status updates.
- Disposable 101-row recovery probe: **100 recovered; 1 remained running**, as described above.
- No production database, real external side effect, or live sensitive approval was used.

## Residual risks

1. The final database fence and an external side effect cannot be atomic. Stop or lease loss can happen after the check and before the OS/provider action begins; in-flight effects are not reversible.
2. A crash between dispatch and result persistence can leave an unknown outcome. Agent jobs avoid automatic replay, so operator reconciliation may be required.
3. Startup expired-lease recovery is capped at 100 rows per call and runs only at worker startup. More than 100 stale running rows require a later start for remaining rows.
4. SQLite serializes writes but does not provide a global one-job limit across multiple backend processes; use one backend process for the intended sequential local mode.
5. SQLite append-only triggers do not protect against a host administrator who can alter the DB file or schema.
6. Shutdown is cooperative and can wait beyond its configured warning timeout for an in-flight handler.
7. No cancellation API, scheduler, distributed worker, or multi-user ownership model is included.

The job engine is not represented as exactly-once or production-ready for deployments outside these documented local constraints. P2.2.3 remains unauthorized and was not started.
