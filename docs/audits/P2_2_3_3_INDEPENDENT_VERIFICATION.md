# P2.2.3.3 — Independent Verification of Recovery and Lease Remediation

**Review outcome:** The P2.2.3.2 recovery and lease remediations are independently verified for ORBIT's documented single-process SQLite deployment. Approval is recommended within that scope. P2.2.4 remains unauthorized and has not started.

## Method

Reviewed the requested P2.2.3.1 adversarial review, P2.2.3.2 remediation report, P2.2.3 implementation report, P2.2.2.4 final verification, and current worker, fencing, reservation, orchestrator, service, API, model and test code. The shared worktree already contained broad uncommitted P2.2 work before this review. No existing files were reverted or replaced; no application source, schema, dependencies, or tests were changed in this review. All additional probes used disposable SQLite databases and mocked or absent external effects.

## M-01 — Recovery scheduling after execution/finalization errors

**Result: Fixed and independently verified.** `JobWorker.process_once` marks recovery pending and schedules the next sweep after a claimed execution exception. The run loop also performs periodic recovery independently of that flag. Recovery failures increase a health counter, retain pending state, record only the exception class, and schedule a bounded exponential retry (capped at 30 seconds). A successful sweep clears pending state and the last recovery error. Poll/recovery work is awaited by the worker loop; it does not create unbounded sweep tasks.

The existing integration test injects an `OperationalError` into the actual `running → succeeded` finalization update and verifies that the same worker later recovers the expired non-retry-safe job without restart. I independently ran a second disposable probe with two sequential injected failures in the real recovery query. The same worker then recovered the job without restart: two failures were counted, final state was failed with the ambiguous-outcome classification, `recovery_pending` was false, and health returned to healthy. Recovery delay is bounded; ordinary polling continues between recovery attempts.

Recovery transactions are bounded by `recovery_batch_size` (maximum 1,000), commit each batch, and repeat until no eligible rows remain. Job updates compare state, generation, lease expiry and cancellation state. Concurrent recovery callers race through conditional updates, so only one can change an observed row. The implementation does not use a lock to serialize separately invoked recovery methods, but database CAS predicates prevent ownership replacement; the production worker's startup and periodic sweeps are sequential.

## M-02 — Job and AgentTask lease consistency

**Result: Fixed and independently verified, with a documented fail-closed boundary race.** Background reservations receive the worker lease duration. `JobLeaseFence` renews the job first, records the confirmed job expiry, then invokes the task-reservation fence with that exact cap. Reservation updates compare owner, token, generation, running status and the still-live task expiry. Recovery reconciles task reservations only after the observed task expiry, with task ID/owner/token/generation/exact-expiry compare-and-swap checks. Reconciliation marks the task failed and clears that old reservation; it never makes an uncertain task executable again. `release_agent_task` is token/generation-bound and cannot release a replacement reservation.

The production-path tests cover a 10-second job lease and assert the stored task lease does not exceed the job lease at dispatch; expiry during a multi-step task blocks the next dispatch; both leases expiring after a worker crash fail closed; and a job expiring before an older, still-live task reservation leaves it untouched until task expiry. After reconciliation, the stale release fails and a reviewed fresh task can be reserved.

An additional concurrent boundary probe raced job heartbeat/task-reservation renewal against recovery. It observed the conservative split outcome where the job renewal committed but the already-expired task reservation could not renew; the task was reconciled as failed while the job row was briefly still running. The fence rejected the execution and the worker's token/generation-guarded failure finalization handles the job. No later dispatch or successful stale completion is allowed. This is a transient state-consistency window across two separately committed rows, not an authorization or replay path. If the worker crashes in that window, the job remains bounded by its lease and later recovery handles it. Do not interpret this behavior as atomic dual-lease renewal.

## Recovery scale and concurrency

Independent disposable SQLite probes inserted expired running jobs and ran the current `recover_expired_leases` implementation with batch size 100:

| Expired jobs | Recovered | Batches | Still running |
| ---: | ---: | ---: | ---: |
| 250 | 250 | 3 | 0 |
| 500 | 500 | 5 | 0 |
| 1,000 | 1,000 | 10 | 0 |

The suite also races two recovery callers, verifies each stale row is transitioned once, and then races two claimers to confirm they claim distinct jobs at the next generation. The recovery and claim SQL use conditional updates; a stale worker's token/generation cannot overwrite a recovered or newer owner. The suite covers expired lease fencing and owner cancellation against stale completion. The 250/500/1,000 scale results and repeated transient-recovery probe are independent experiments, not committed regression tests.

## Cancellation, Emergency Stop, and worker lifecycle

The full production-path test suite verifies queued and retry-wait cancellation, cooperative cancellation between AgentTask steps, cancellation during approval authorization validation, cancellation winning a stale-worker completion race, and Emergency Stop winning against a running handler's later completion. Emergency Stop terminalizes current jobs and clears ownership; job enqueue continues through SecurityAuthority. Worker restart sees terminalized stopped jobs rather than replaying them. Recovery predicates preserve cancellation timestamps, and stale worker updates require the current token and generation.

The worker health and retry tests exercise transient polling failure, heartbeat loss, recovery health fields, bounded retry attempts/backoff, non-retry-safe AgentTask outcomes, and database-session closure. A separate disposable shutdown probe held a synchronous handler without cooperative fence checks: `stop(timeout=0.1)` remained pending after the timeout, persisted cancellation, and returned only after the handler was released; final job state was cancelled. This confirms the documented drain-timeout behavior. Python cannot safely terminate an arbitrary blocked synchronous handler or revoke an OS/provider operation already dispatched. Shutdown is cooperative, not a hard process-exit deadline.

No durable human-approval wait lifecycle exists. An owner can cancel a queued job while its AgentTask is awaiting approval. A running job is not parked for a human decision; this remains a future design requirement and is not counted as implemented.

## Security assessment

No bypass was found in the reviewed path. Agent jobs use the fixed `agent_task_execution` handler and validated task/approval identifiers; payloads do not select arbitrary tools or commands. The orchestrator and ToolRegistry retain SecurityAuthority, approval identity binding, DailyPolicyLimit and allowlist checks. Emergency Stop is checked through those existing paths and the job fence. Owner-scoped API/service operations, idempotency constraints, lifecycle audit events and append-only event protections remain in place. Approval IDs stay bound to owner, task, step and exact action/resource/payload. Uncertain AgentTask side effects are not automatically retried.

Residual external-side-effect race: an operation that passes the final ownership check and has already entered a synchronous handler or OS/provider call cannot be rolled back by lease loss, cancellation or Emergency Stop. Later dispatch and job-state writes remain fenced. SQLite file access by a principal outside the application is also outside append-only trigger protection.

## Test quality and results

Tests use temporary SQLite databases and exercise production `JobWorker`, `JobLeaseFence`, `AgentTaskReservation`, `AgentOrchestrator`, `ToolRegistry`, `JobService` and API paths; external dispatch is mocked. Assertions verify state, ownership, generations, persisted events, blocked subsequent dispatch and task reservation cleanup rather than only successful HTTP responses.

- Backend: **116 passed** — `python -m pytest -q -p no:cacheprovider --basetemp=.review2233`.
- Desktop: **18 passed across 3 files** — `npm.cmd test -- --configLoader runner`.
- Additional independent probes: recovery scale 250/500/1,000; two repeated transient recovery query failures followed by same-worker recovery; concurrent job/task lease renewal versus recovery; uncooperative synchronous handler shutdown.
- `git diff --check`: passed. Git emitted line-ending/config-ignore warnings for existing dirty files; no whitespace errors were reported.
- TypeScript and production build were not rerun for this backend reliability verification. The current review changed no frontend source; prior P2.2.3.2 results are recorded in its implementation report.

One initial invocation using the repository's `.venv` could not create that Python process in this environment. The full suite was rerun successfully with the available `python` interpreter. No production database was opened or modified.

## Residual risks and recommendation

- Recovery is designed for one backend process using SQLite, not a distributed multi-host worker fleet.
- Job and task lease renewal are separate commits; the tested expiry boundary can leave a brief `job=running` / `task=failed` state while the worker fails closed. No dispatch or successful stale completion was observed.
- A non-cooperative synchronous handler can outlive the configured shutdown drain timeout; shutdown waits for its return.
- Already-started external side effects cannot be revoked or made exactly-once.
- Durable human approval waiting is not implemented.
- Scale and repeated transient-failure probes are independent review experiments, not persistent automated tests.

**Approval recommendation:** Approve P2.2.3 for the documented single-process SQLite deployment, with the residual limits above retained in operational documentation. Do not infer distributed-worker suitability or durable human approval support. P2.2.4 remains blocked until separately authorized.
