# P2.2.3 — Recovery, Cancellation & Reliability Hardening

**Status:** Implemented; automated verification passed; waiting for independent review. No commit or push was made.

## Scope delivered

The SQLite job worker now recovers expired running jobs through repeated bounded batches. `JobWorker.recover_expired_leases` selects at most `ORBIT_JOB_RECOVERY_BATCH_SIZE` candidates, applies generation, state, lease-expiry and cancellation-state compare-and-swap predicates, commits that batch, then continues until no eligible rows remain. A renewed lease or a concurrent recovery causes the stale update to affect zero rows. Each batch uses a short transaction; inference and handler work remain outside the claim/read transactions.

An additive `background_jobs.cancellation_requested_at` column records cancellation intent. Existing records are preserved by `init_db`; no other job columns were changed for this phase. `POST /api/v1/jobs/{job_id}/cancel` uses the authenticated owner identity. It immediately terminalizes queued and retry-wait jobs; for running jobs it persists a request and leaves the job running until a cooperative execution boundary observes it. Repeated requests for a terminal job return HTTP 409, and an unknown or differently owned job returns HTTP 404.

`JobLeaseFence` checks job generation, worker token, lease, persisted cancellation and a monotonic deadline. The orchestrator checks the fence between steps. `ToolRegistry` checks it before authorization and immediately before dispatch, so cancellation during approval validation prevents the subsequent dispatch. A cancellation arriving after the last dispatch fence but before job completion wins through a conditional terminal update. Emergency Stop still clears current ownership and terminalizes affected job/task rows; stale workers cannot overwrite those rows.

## Retry, timeout and shutdown behavior

- Automatic retries remain limited to errors explicitly classified retryable on jobs marked retry-safe, with attempt caps and capped exponential backoff plus jitter. Agent task jobs remain non-retryable because a step may have external side effects.
- Execution timeout is cooperative, configured by `ORBIT_JOB_EXECUTION_TIMEOUT_SECONDS` (default 900 seconds, accepted range 1–86400). The deadline uses monotonic time and is checked by the fence/heartbeat. Timeout becomes a terminal failure and is not automatically retried. It cannot interrupt arbitrary synchronous Python or revoke an already-started OS/provider operation.
- Recovery batch size is configured by `ORBIT_JOB_RECOVERY_BATCH_SIZE` (default 100, accepted range 1–1000). Recovery health includes pending state, last recovered count, successful batch count, failure count and exception class. No payload or exception message is exposed in this health summary.
- After the worker shutdown drain timeout, the worker records cooperative cancellation and marks its in-process fence lost, then waits for the current handler to return. Python threads and started external operations are not forcibly killed. If the database write fails, the local fence still fails closed and the job is left for lease recovery.
- A cancelled job recovered after lease expiry is terminalized as cancelled, with the outcome of any already-started operation documented as uncertain. Other non-retry-safe expired work is failed rather than replayed.

## Verification

Automated tests use temporary file-backed SQLite databases and mocked external tool side effects. The suite covers recovery of 250 expired rows with a batch size of 37 (seven batches, all 250 handled in one invocation), two concurrent recovery callers, subsequent concurrent claims of distinct generations/jobs, queued and retry-wait cancellation, terminal recancel rejection, running cooperative cancellation, cancellation between real orchestrator steps, cancellation while approval authorization is paused, stale completion after cancellation, Emergency Stop during an in-flight handler, cooperative shutdown, timeout without retry, existing lease fencing, worker polling/heartbeat failures, session closure during handlers, approval binding and existing security checks.

Results from the final run:

- Backend: **110 passed** (`python -m pytest -q -p no:cacheprovider --basetemp=.test-tmp`).
- Desktop: **18 passed across 3 files** (`npm.cmd test -- --configLoader runner`).
- TypeScript: **passed** (`npx.cmd tsc --noEmit`).
- Production frontend build: **passed** (`npm.cmd run build -- --configLoader runner`).
- `git diff --check`: **passed**.


No physical external operation, multi-process deployment, or non-cooperative handler was used to claim interruption behavior. Tests ran against disposable SQLite databases; the configured application database was not used by the added tests.

## Security and residual limitations

Cancellation does not undo a dispatched side effect. The final ownership/cancellation check and arbitrary dispatch cannot be one atomic operation with the operating system or an external provider. A long-running synchronous handler that does not check the fence can continue until it returns; after lease loss, timeout, cancellation or shutdown becomes known, no later cooperative tool dispatch may pass the fence. The shutdown path may therefore wait beyond its warning timeout for an uncooperative handler.

The engine remains a single-process SQLite deployment design. SQLite serializes writes, but this work does not establish a multi-host distributed worker guarantee. Approval waiting remains the existing synchronous authorization flow: queued tasks can be cancelled while awaiting user approval, and cancellation during approval validation is checked before tool dispatch; no new approval-wait scheduler or UI was added. No scheduled jobs, Redis/Celery, dependency changes, arbitrary command dispatch, or cloud execution were added.

Independent review is still required. P2.2.4 has not started.
