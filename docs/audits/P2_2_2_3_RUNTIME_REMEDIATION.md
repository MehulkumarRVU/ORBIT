# ORBIT P2.2.2.3 — Runtime Execution Blocker Remediation

**Status:** Remediation and requested regression coverage implemented; awaiting independent review. P2.2.2 remains unapproved. P2.2.3 has not started. No dependency or schema changes, commits, or pushes were made.

## Files changed

- Runtime: `backend/app/models/entities.py`, `backend/app/jobs/fencing.py`, `backend/app/agents/orchestrator.py`.
- Regression coverage: `backend/tests/test_jobs.py`, `backend/tests/test_api.py`.
- Documentation: `README.md`, `TECH.md`, `docs/development/PROJECT_STATUS.md`, and the updated [P2.2.2.2 independent verification](P2_2_2_2_INDEPENDENT_VERIFICATION.md).
- This report: `docs/audits/P2_2_2_3_RUNTIME_REMEDIATION.md`.

## Root cause

`AgentTask.execution_lease_expires_at` used SQLAlchemy `DateTime(timezone=True)`. SQLite does not preserve timezone metadata for this type: an aware UTC value is persisted as a timezone-less `DATETIME` string and loaded by SQLAlchemy as a naive Python `datetime`. `AgentTaskReservation.assert_owned` then issued an ORM bulk `UPDATE` with the predicate `execution_lease_expires_at > now`, where `now` came from the aware UTC clock. SQLAlchemy’s default `synchronize_session="auto"` evaluator compared the loaded naive value with the aware value and raised `TypeError` before executing the update. The method caught SQLAlchemy database exceptions, but not this Python comparison error.

This is a persistence-boundary mismatch, not a bad lease timestamp or an expired reservation. Existing reservation timestamps were UTC; SQLite simply discarded the timezone marker when reading them.

## Exact fix

`backend/app/models/entities.py` now defines `UTCDateTime`, a SQLAlchemy `TypeDecorator`, and maps the AgentTask reservation lease column through it:

- Python values are normalized to timezone-aware UTC.
- SQLite writes the same UTC wall-clock `DATETIME` representation used before this remediation, preserving existing rows and schema compatibility.
- SQLite values are restored as timezone-aware UTC when read.
- Other dialects receive timezone-aware UTC on bind and result.

The underlying column remains `DATETIME`; no schema migration or database rewrite is needed. A regression checks both the Python UTC-aware result and the unchanged timezone-less SQLite storage representation, followed by a successful ownership refresh and explicit expiry rejection.

The real background execution regression exposed another lifecycle issue: after `AgentOrchestrator.execute` released its task reservation, the worker’s post-handler `JobLeaseFence.assert_owned` still invoked the task-reservation callback and interpreted the expected release as ownership loss. `backend/app/jobs/fencing.py` now permits detaching the task callback, and `backend/app/agents/orchestrator.py` detaches it after the last task step and before reservation release. Per-step and per-tool-dispatch task checks still run; the worker’s post-handler job token/generation/lease check remains in force.

## Real execution regression coverage

Two disposable file-backed SQLite tests run the actual orchestration and security path and mock only tool dispatch:

- **Synchronous endpoint:** `test_sync_agent_endpoint_completes_real_task_with_mocked_dispatch` posts to `/api/v1/agent/tasks/{id}/execute`. The response is 200 with task status `completed`, the step is `completed`, and the mocked `get_time` dispatch was called exactly once.
- **Background worker:** `test_real_background_agent_task_completes_with_closed_db_connection_at_dispatch` enqueues an allowlisted agent-task job and runs `JobWorker.process_once`. The job ends `succeeded`, the task ends `completed`, the reservation fields are cleared, dispatch occurs exactly once, and the SQLAlchemy engine has zero checked-out connections while dispatch runs.
- `test_real_synchronous_agent_task_reservation_dispatch_and_release` separately verifies orchestrator completion and reservation release.

These are real AgentTask, reservation, SecurityAuthority, ToolRegistry, worker, and persistence paths. Only `_dispatch` is replaced with a local test function; no OS application or external operation is launched.

## Additional regression coverage

- Reservation lease round-trips as aware UTC through SQLite; expired ownership fails closed and an expired running reservation is not reclaimed.
- A stale reservation cannot assert ownership or release a newer reservation token/generation.
- The ToolRegistry fence test now lets the first fence check pass and rejects on the second, immediately-before-dispatch check; dispatch count remains zero.
- A SQLAlchemy `OperationalError` injected during an active worker heartbeat marks the fence lost, blocks the next cooperative side effect, and records a failed job with `execution_fence_lost`.
- A transient SQLAlchemy polling error moves worker health to `degraded`; the next successful poll returns it to `healthy`.
- A tracked SQLAlchemy Session test blocks inside a long-running handler and verifies the worker’s job-read Session has already closed and no connection is checked out for the handler duration.
- Existing stale job generation, approval binding, Emergency Stop, queue admission, owner isolation, and regression tests continue to run in the complete suite.

## Verification results

- Backend full regression suite: **98 passed** (`python -m pytest -q -p no:cacheprovider --basetemp=.test-tmp` from `backend`).
- Desktop Vitest: **18 passed across 3 files** (`npm.cmd test -- --configLoader runner`).
- TypeScript check and production frontend build: **passed** (`npm.cmd run build -- --configLoader runner`; Vite transformed 1,590 modules).
- `git diff --check`: **passed** after the final report and documentation changes.
- No dependency or database schema changes were introduced. Temporary test databases were under `backend/.test-tmp` and removed after verification.

## Security and remaining limitations

The change preserves `SecurityAuthority`, Emergency Stop, exact owner/task/step/action/resource/payload approval binding, daily policy checks, `ToolRegistry`, allowlisted tools, owner-scoped jobs, generation/token fencing, and fail-closed stale reservation behavior. The task fence remains active until all task steps finish; the job fence remains active through worker result commit.

The check-to-side-effect gap remains: Stop or lease loss can occur after the last successful fence check and before an arbitrary external operation begins. An already-dispatched operation cannot be revoked. A process failure after dispatch and before result persistence can still leave an uncertain outcome; agent jobs are not automatically replayed. SQLite is the supported persistence target for the serialized admission and worker behavior, owner identity remains single-owner, and this phase does not add a cancellation API, scheduler, or distributed worker system.

The new automated tests use mocked tool dispatch and do not constitute physical Windows automation testing. P2.2.2 still requires independent review of this remediation before approval. P2.2.3 remains unauthorized.
