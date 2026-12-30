# P2.2.3.1 — Independent Adversarial Review

**Review result:** P2.2.3 is **not approved yet**. Two medium reliability findings need remediation or an explicitly accepted operational recovery policy before approval. No source, schema, test, or dependency files were changed during this review. No commit or push was made.

## P2.2.3.2 remediation status

The authorized remediation now implements periodic recovery sweeps and schedules recovery after claimed-job execution exceptions (M-01), passes the job lease duration into background task reservations, caps reservation renewal at the current job lease, and reconciles expired task reservations only with owner/token/generation/expiry predicates (M-02). New tests cover an actual finalization-write fault followed by recovery without restart, the 10-second job lease, task expiry during execution, both leases expired on worker crash, stale release, and fresh-task reservation after abandoned-task reconciliation. The final backend suite passed **116 tests**; desktop passed **18 tests**, TypeScript and production build passed. These are implementation verification results, not independent approval; both findings remain pending independent verification. See [P2.2.3.2 remediation report](P2_2_3_2_RECOVERY_LEASE_REMEDIATION.md).

L-01 is clarified and has a queued-task regression: a queued job whose AgentTask is awaiting approval can be cancelled while the task remains awaiting approval. Running-job cancellation during synchronous approval validation is separately covered. The job worker does not park jobs awaiting a human decision; durable human approval waiting remains a future design requirement.

## Method and worktree boundary

The review inspected the current worker, fencing, job service, API, orchestrator, tool registry, reservation, Emergency Stop, schema/migration code, and the tests. The worktree contains uncommitted P2.2 files and P2.2.3 edits together. Because earlier phases were not committed, `git diff` is against an older base and cannot reliably assign every changed hunk to one phase. The P2.2.3 touch points are the job worker/fence/service, cancellation route and schema, orchestrator/tool fence path, additive cancellation column, worker settings, related tests, README/TECH/status, and the P2.2.3 implementation report. Prior approval binding, task reservation, job schema, and P2.2 audit artifacts are also present. Nothing was reverted or overwritten.

Additional race/scale probes used disposable SQLite databases and mocked/no external effects. The requested backend and desktop suites were rerun.

## Findings

### Critical

None confirmed.

### High

None confirmed.

### Medium

#### M-01 — An expired running job can remain stranded after a transient execution/finalization database failure

`JobWorker.process_once` marks the local fence lost and rethrows an exception, while `JobWorker.run` retries polling. The run loop only calls `recover_expired_leases` when `recovery_pending` is true. `process_once` does not set that flag when the handler/finalization path raises. If the database error prevents the terminal job update, the row remains `running`; after its lease expires, ordinary subsequent polls only call `_claim_one`, which selects queued/retry-wait rows. No recovery pass occurs until another startup or some unrelated recovery error sets the flag.

**Disposable reproduction:** injected an `OperationalError` from the claimed-job execution/finalization boundary, allowed the lease to expire, then ran another `process_once`. It returned `False`, `recovery_pending` stayed false, and the expired job remained `running`. This reproduces the lack of an in-process recovery pass after a transient error in the claimed-job path. The existing transient-poll test only verifies worker survival after `_claim_one` fails; it does not test recovery of a claim whose finalization failed.

**Impact:** durable work can remain stuck until backend restart even after SQLite is available again. This conflicts with the requested recovery-after-transient-failure behavior. This is an availability/reliability finding; no unauthorized dispatch was observed.

**Required before approval:** schedule periodic/bounded expired-lease sweeps or reliably keep recovery pending until the affected lease is eligible and recovered. Add an isolated test that injects the finalization failure, restores the database, advances/expires the lease, and proves the same running worker recovers it without restart.

#### M-02 — Job and AgentTask lease durations can diverge and strand the task reservation

`JobWorker.lease_seconds` is configurable down to 10 seconds, while `AgentOrchestrator` calls `reserve_agent_task` with its independent default of 120 seconds. Recovery updates the linked task only if `AgentTask.execution_lease_expires_at <= batch_now`. If the job lease expires first, recovery can fail/cancel the job but leave the task in `running` with its reservation token. The reservation helper only accepts tasks in `planned` or `awaiting_approval`, so expiry alone does not make that task executable again.

**Disposable reproduction:** created an expired running agent job with a still-live task reservation, ran recovery, and observed `job_state=failed` while `task_state=running`. The state is reachable when a configured job lease is shorter than the reservation default. It is not the default 120-second configuration, but the allowed configuration range includes it.

**Impact:** the job is safely not replayed, but the associated task may remain permanently unavailable for a fresh execution. This is a fail-closed availability problem, not an authorization bypass.

**Required before approval:** couple the task reservation duration to the worker lease or add a safe, generation/owner-bound task cleanup path when recovering the corresponding expired job. Add a test using the shortest supported job lease and a longer task reservation, then verify the task becomes a clear terminal/review-required state without clearing a newer reservation.

### Low

#### L-01 — The approval-wait cancellation test pauses authorization, not a human approval wait

`test_cancellation_during_approval_validation_blocks_dispatch` uses an already approved, task/step-bound request and pauses `SecurityAuthority.authorize`. It proves cancellation arriving during validation prevents tool dispatch. It does not exercise an AgentTask genuinely waiting for user approval. The job lifecycle has no `awaiting_approval` state; a queued job can be cancelled before claim, while a job that starts without its required approval is not parked as a durable approval-waiting job.

**Recommendation:** document that P2.2.3 supports cancellation of queued jobs whose task is awaiting approval, and add that exact scenario as a test. If jobs are expected to remain running while waiting for a human, that lifecycle is not implemented and needs a separate design decision.

## Finding-by-finding assessment

### Recovery and ownership

- **Bounded iterative recovery:** Verified. The implementation selects up to the configured batch size, commits each batch, and repeats until no eligible snapshot remains.
- **250/500/1,000 expired jobs:** Independent disposable probes recovered **250/250 in 3 batches**, **500/500 in 5 batches**, and **1,000/1,000 in 10 batches** at a batch size of 100. Each invocation ended with `recovery_pending=false`.
- **Generation/expiry compare-and-swap:** Verified in the recovery update: state, generation, lease expiry, and cancellation-nullness are predicates. Terminal job transitions are also rejected by the SQLite trigger.
- **Concurrent recovery and claiming:** The added test runs two recovery callers over the same rows and then two claimers. It verifies each stale row is recovered once and claimers receive distinct jobs/generations. Independent run passed.
- **Concurrent recovery and heartbeat:** A disposable two-thread probe raced a heartbeat against recovery for an already expired row. The heartbeat returned false, recovery updated one job, and the final job state was failed. This demonstrates a fail-closed outcome for the expired case. A boundary-timing stress test with a lease becoming due during the SQLite transaction is not present; CAS predicates and SQLite write serialization provide the protection, with transient database errors retried only when recovery is pending.
- **Transient recovery errors:** Direct isolated probe injected a first-call database error into recovery, observed `recovery_pending=true` and one failure, then a second call recovered the row and cleared pending. This validates retry when the recovery routine itself fails. M-01 is separate: execution/finalization errors do not schedule a later recovery pass.
- **Newer ownership:** Old generation/token completion updates are fenced. Recovery's state/generation/expiry predicates reject a renewed lease or newer generation. No stale overwrite was reproduced.
- **Terminal states:** Legal transitions remain queued→running/cancelled, running→retry_wait/succeeded/failed/cancelled, and retry_wait→running/failed/cancelled. Succeeded/failed/cancelled cannot be reopened. Recovery and cancellation updates use only legal running/queued/retry-wait terminal transitions.

### Cancellation and race outcomes

- **Queued/retry-wait:** Service tests verify immediate persisted cancellation and terminal recancel rejection. Claims exclude rows with a cancellation timestamp.
- **Running/cooperative:** The cancellation timestamp is persisted. The lease fence checks it before tool dispatch; an owner cancel that arrives while a handler is cooperative prevents later dispatch.
- **Between steps / during tool dispatch:** The actual `AgentOrchestrator` and `ToolRegistry` paths are exercised with mocked dispatch. Cancellation during the first mocked tool call allows that already-started call to return but prevents the next step. This is best-effort cancellation, not rollback.
- **Approval authorization:** An approved request is paused inside authorization; cancellation occurs, and the final dispatch fence blocks the tool. A human approval-wait state is not represented (L-01).
- **Lease loss:** The existing stale-worker tests verify later dispatch and completion are rejected after lease recovery. A disposable race of cancellation plus expired-lease recovery ended cancelled; the stale generation could not restore success.
- **Emergency Stop:** The Stop path terminalizes running/queued/retry-wait jobs and clears the worker token/lease. An in-flight mocked handler test confirms its later completion does not overwrite cancelled state. On restart, Stop has already terminalized queued work; API enqueue still passes `SecurityAuthority` and is denied while Stop remains active.
- **Cancellation vs successful completion:** A controlled disposable probe paused the worker after its final fence check and before the success update, persisted cancellation, and resumed. The job ended cancelled. If completion commits first, cancellation reads a terminal state and returns conflict. The success update requires `cancellation_requested_at IS NULL`, so a persisted cancellation cannot be overwritten by success.
- **External operation already started:** Cannot be revoked by this design. No claim of guaranteed rollback is made.

### Execution fencing

`ToolRegistry.execute` checks the injected fence before authorization and again immediately before `_dispatch`. The orchestrator checks it at the beginning of each step and immediately after each registry call. `JobLeaseFence` verifies owner, running state, token, generation, unexpired lease, cancellation timestamp and monotonic timeout. Ownership uncertainty fails closed. A stale worker can remain inside an already-started synchronous operation, but cannot pass a subsequent cooperative fence. The unavoidable interval between final check and external dispatch remains.

### Retry, timeout, shutdown and health

- Retries require both `JobExecutionError.retryable` and `retry_safe`, and respect the smaller of job/worker attempt caps. Delay grows exponentially with jitter and is capped. AgentTask jobs are created with `retry_safe=False`; ambiguous expired outcomes fail instead of replaying.
- Timeout uses a monotonic deadline checked by the fence/heartbeat. It prevents later cooperative dispatch and ends as a non-retryable failure; it cannot stop a blocking handler until that code returns/checks the fence.
- Shutdown leaves unclaimed queued jobs queued. In-flight cooperative shutdown persists cancellation and finalizes cancelled. An independent disposable probe with an uncooperative synchronous handler confirmed `stop(timeout=0.1)` remained pending past the timeout, persisted cancellation, and returned only after the handler was released; final state was cancelled. This is documented behavior, not a hard shutdown deadline.
- Poll and recovery errors are bounded by exponential backoff in `run`; health fields expose state, counts, pending status and exception class. Poll recovery works for transient `_claim_one` errors. M-01 identifies the missing recovery scheduling after a claimed-job finalization exception.

### Security preservation

- **SecurityAuthority / Emergency Stop:** Agent runtime and each tool authorization still pass through `SecurityAuthority`; Stop denies authorization and fences current job/task ownership.
- **ApprovalRequest:** Existing approval binding continues to match owner, AgentTask, step, action, resource and payload. Dispatch remains behind server-side approval validation; single-use approval may be consumed even when cancellation wins immediately afterward, which is safe but requires a fresh approval.
- **DailyPolicyLimit:** Tool calls still authorize with the existing daily policy path; no bypass was introduced.
- **ToolRegistry:** No arbitrary shell or Python dispatch is added. Job payload validation selects only the fixed `agent_task_execution` handler.
- **Owner isolation / idempotency:** API routes require owner auth and use the current single-owner identity. `JobService` scopes read/cancel by owner; the unique owner/idempotency index and active-resource index remain. The API cancellation test exercises the authenticated owner route; cross-owner service list/get are covered. A direct cross-owner `cancel` API scenario is not independently testable with the current single-owner mapping and would be useful regression coverage.
- **Audit history:** Cancellation, shutdown, recovery and job lifecycle events are appended. Existing SQLite triggers reject update/delete of `BackgroundJobEvent`; they protect against application writes, not a principal with direct database-file access.

## Test quality and results

Tests use temporary SQLite databases. External tool dispatches are mocked. The new tests exercise production `JobWorker`, `JobService`, `JobLeaseFence`, `AgentOrchestrator` and `ToolRegistry` paths for cancellation/fencing; direct helper assertions alone are not counted as proof of the full path. The large 250/500/1,000 probes and transient-finalization probe are independent review experiments, not committed tests.

Independent regression run:

- Backend: **110 passed** (`python -m pytest -q -p no:cacheprovider --basetemp=.review-tmp`).
- Desktop: **18 passed across 3 files** (`npm.cmd test -- --configLoader runner`).

No production database was opened or modified. The worktree is still uncommitted; no commit or push was made.

## Approval recommendation

**Do not approve P2.2.3 yet.** The core cancellation CAS and dispatch fencing behaved correctly in the probes, and recovery handled up to 1,000 rows in bounded batches. M-01 means an execution-path database failure can strand an expired job until restart; M-02 means supported lease configuration can leave its AgentTask permanently reserved. Resolve both or provide a reviewed, tested operational recovery policy. L-01 should also be clarified and covered as queued cancellation of an actually approval-waiting task. P2.2.4 must remain blocked.
