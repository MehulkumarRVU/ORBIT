# P2.2.3.2 — Recovery and Lease Consistency Remediation

**Status:** Implemented and regression-tested; awaiting independent review. P2.2.3 is not approved yet, and P2.2.4 has not started. No commit or push was made.

## M-01 — Recovery after execution/finalization errors

### Root cause

The worker's recovery routine was called at startup and when `recovery_pending` was already set. A claimed-job execution/finalization exception did not set that flag. The run loop could return to polling while leaving a row `running`; ordinary claims do not select running rows, so the expired lease could remain until a backend restart.

### Change

`JobWorker.run` now performs periodic bounded recovery sweeps. The interval is derived from polling (`poll_seconds × 10`, clamped to 1–30 seconds). Claimed-job execution exceptions schedule recovery and mark the worker recovery-pending. Recovery errors use bounded exponential retry delay (capped at 30 seconds) and remain supervised by the worker loop. The worker health snapshot exposes pending state, last recovered job/batch counts, task reconciliation count, cumulative recovery failures, and only the exception class for the last recovery error.

Recovery retains state, generation, lease-expiry and cancellation-state compare-and-swap predicates. Each job batch commits independently. Task reservation reconciliation also uses a bounded batch and checks the observed owner, token, generation and expiry before changing a row.

### Automatic reproduction

A disposable SQLite integration test uses a `Session` that injects one `OperationalError` specifically on the real worker's final `running → succeeded` database update. The worker's own polling loop continues without restart. Once the 10-second test lease expires, periodic recovery marks the ambiguous, non-retry-safe job failed with `lease_expired_unknown_outcome`. Health reports one recovered row and `recovery_pending=false`. No external side effect is invoked.

## M-02 — Job and AgentTask lease consistency

### Root cause

The worker lease was configurable down to 10 seconds, but background `AgentTaskReservation` used a separate 120-second default. Recovery could expire the job before its linked task reservation expired and therefore leave a task in `running`. A stale worker could also refresh the task before discovering it had lost the job lease.

### Change

- `AgentOrchestrator.execute` passes the background worker's lease duration to `reserve_agent_task`; synchronous execution retains its existing 120-second default.
- The job fence records its successfully renewed lease expiry. Its bound task-reservation renewal is capped at that exact deadline, so task ownership cannot outlive the job lease.
- Background execution verifies the job fence before refreshing the task reservation. A lost job lease therefore cannot renew a task reservation.
- Periodic recovery reconciles running AgentTask reservations only after their own lease expiry is observed. The update compares task ID, owner, token, generation and expiry, marks the task failed with an uncertain-outcome summary, and clears the old reservation. It never resets an abandoned task to an executable state or automatically replays it.
- The orchestrator ends its read transaction after loading the task and after ownership checks, preserving the existing short-session behavior before tool dispatch.

### Lease and crash behavior

A 10-second worker lease produces a task reservation with the same duration, and a dispatch-time probe confirmed the persisted task expiry did not exceed the current job expiry. If a reservation expires during a tool operation, its next fence check fails; later steps do not dispatch. If the job and task leases both expire after a worker crash, recovery fails the job and task and clears only the matching old reservation. A stale release cannot clear another token/generation. If an old task reservation outlives its job due to pre-remediation state, the first sweep leaves that still-live reservation intact; a later periodic sweep reconciles it only after its own expiry. The failed task is not automatically reusable; the owner must create/review a fresh task.

## Human approval lifecycle

No new approval workflow was implemented. Jobs have no durable `awaiting_approval` state. An owner can cancel a queued job while its AgentTask is awaiting approval. A running job is not parked for a human decision; missing approval follows the existing authorization/result behavior. Cancellation during synchronous authorization validation is checked before the subsequent tool dispatch. Durable human approval waiting remains a future architecture requirement.

## Verification

Regression coverage added for:

- A real finalization database failure followed by same-worker recovery without restart.
- A 10-second worker lease and task reservation cap.
- Reservation expiry during a real multi-step orchestrator execution; only the first mocked dispatch occurs.
- Worker crash with both job and task leases expired.
- A job expiring before an otherwise-live task reservation, followed by safe task reconciliation after that task lease expires.
- Stale task release after reconciliation and fresh-task reservation after review.
- Cancellation of a queued job whose AgentTask remains awaiting human approval.
- Existing recovery, cancellation, lease-fencing, approval, Emergency Stop, retry, timeout and worker-session regressions.

Final verification:

- Backend: **116 passed** (`python -m pytest -q -p no:cacheprovider --basetemp=.phase2232-final2`).
- Desktop: **18 passed across 3 files**.
- TypeScript: **passed** (`npx.cmd tsc --noEmit`).
- Production build: **passed** (`npm.cmd run build -- --configLoader runner`).
- `git diff --check`: **passed** after the documentation updates.

Tests use temporary SQLite databases and mocked dispatch; no production database or real external side effect was used. One initial full run caught a checked-out SQLite connection at tool dispatch after lease-order changes. The orchestrator read transaction is now closed at the authorization/fence boundaries; the existing dispatch-session regression passed on the final full run.

## Remaining limitations

Cancellation and lease loss cannot revoke an operation that already entered a synchronous OS/provider call. The worker waits for a non-cooperative handler to return, even after the shutdown drain timeout. Expired/uncertain AgentTasks are failed and require a fresh owner-reviewed task; they are not automatically made executable. Recovery is designed for the documented single-process SQLite deployment, not a distributed multi-host worker cluster. Durable human approval waiting is not implemented.

Independent verification is required before P2.2.3 approval. Do not start P2.2.4.
