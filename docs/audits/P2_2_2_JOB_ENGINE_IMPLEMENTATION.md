# P2.2.2 — Persistent Background Job Engine

**Status:** Foundational engine implemented; P2.2.2.1 remediation implemented and awaiting independent review. No commit or push was made. Redis/Celery and other dependencies were not added.

P2.2.2.1 remediation subsequently added task reservations, job fencing generations, per-dispatch checks, task-bound approvals, atomic queue admission and worker resilience. See [P2.2.2.1 remediation report](P2_2_2_1_REMEDIATION_REPORT.md) for current behavior and validation.

## Delivered architecture

P2.2.2 adds an SQLite-backed local job engine without replacing `AgentOrchestrator`, `ToolRegistry`, `SecurityAuthority`, or the existing synchronous endpoint. The worker currently supports exactly one job type, `agent_task_execution`. The request payload contains only an existing task ID and its approval request IDs; it cannot name an arbitrary Python function, shell command, tool name, or executable.

The new authenticated endpoints are:

- `POST /api/v1/jobs` — enqueue agent-task execution; requires an `Idempotency-Key` header and returns `202 Accepted`.
- `GET /api/v1/jobs` — list the owner’s jobs (bounded to 100).
- `GET /api/v1/jobs/{job_id}` — retrieve one owner-scoped job; an unknown or other-owner ID returns 404.

The original `POST /api/v1/agent/tasks/{task_id}/execute` remains synchronous for compatibility. Desktop API/UI changes are not included; the new API is available as a backend foundation for a later UX phase.

## Persistence and migration

Added `BackgroundJob` and `BackgroundJobEvent` in `backend/app/models/entities.py`.

`BackgroundJob` stores a unique ID, stable non-secret owner ID, allowlisted job type, task resource key, minimal JSON input, lifecycle state, created/updated/scheduled/started/completed timestamps, attempt/max-attempt counts, retry time, lease expiration, worker token, monotonic ownership generation, server-owned retry safety flag, safe error classification/summary, and idempotency key. A unique owner/idempotency index protects duplicate submissions. A partial unique owner/job type/resource index prevents more than one active job for the same agent task. `AgentTask` has a separate token/generation reservation shared by synchronous and background execution.

`BackgroundJobEvent` stores lifecycle type, bounded safe detail, owner, job ID and timestamp. SQLite triggers block event update/delete. A state-transition trigger permits only documented edges and prevents terminal jobs from returning to queued/running. The existing append-only `tool_executions` guards remain intact.

`init_db` uses existing `Base.metadata.create_all` initialization, so the two new tables/indexes are created additively on existing SQLite databases. No existing table or historical task row is altered, backfilled, or deleted. This project still does not have a general versioned migration framework. Existing `AgentTask` rows do not gain an owner field; current ORBIT is a single-owner service and all jobs use the server-derived stable identity `owner`, never the bearer token. A real multi-user identity system must add and migrate task ownership before enabling multi-user access.

Input persisted to a job is just `{task_id, approval_ids}`. Responses omit the job payload and worker token. The engine does not copy credentials, conversation text, screenshots, raw provider context, or tool arguments into new job rows.

## Lifecycle and worker

States: `queued`, `running`, `retry_wait`, `succeeded`, `failed`, and `cancelled`.

Allowed transitions:

```text
queued ──> running ──> succeeded
   └─────> cancelled   ├────> failed
                       ├────> cancelled
                       └────> retry_wait ──> running | failed | cancelled
```

Service checks and a SQLite trigger enforce transition rules. The API admits a bounded number of pending jobs (`ORBIT_JOB_MAX_PENDING`, default 100). A sequential `JobWorker` starts in FastAPI lifespan after database initialization. Claiming is one conditional SQLite update over the oldest due queued/retry row; it increments attempt count, binds a random worker token and sets a lease in the same short transaction. The transaction commits before handler work. A separate SQLAlchemy session renews the lease while execution runs. Completion updates require the same active state and claim token.

Startup recovery examines expired running leases. Since agent-task execution can contain external side effects, an expired job is marked `failed` with `lease_expired_unknown_outcome`, and is not replayed. The handler re-loads the task and calls the existing `AgentOrchestrator.execute`; tool execution stays behind `ToolRegistry`, `SecurityAuthority`, exact ApprovalRequest consumption and current DailyPolicyLimit checks.

Retry configuration uses capped exponential backoff plus bounded jitter. The infrastructure schedules retries only when both a handler classifies a failure retryable and the persisted job is marked retry-safe. The only production handler, agent-task execution, is always marked not retry-safe. Thus `ORBIT_JOB_MAX_ATTEMPTS` is recorded/configurable, but does not authorize blind replay of a consequential plan. Retry behavior is covered through an injected test handler; there is not yet a production job type eligible for automatic retry.

Shutdown stops new claims and waits for an in-flight handler to finish. Python cannot safely terminate a running external operation; if the configured drain timeout expires, the worker logs and continues waiting rather than claiming the operation was cancelled. The lease heartbeat maintains execution ownership while the handler runs.

## Security controls

- New API routes have explicit `require_owner_auth` dependencies in addition to the global `/api/v1` token/loopback middleware.
- Owner identity is server-derived and contains no token material. Task/job reads use an owner predicate.
- Job type is fixed; input validation rejects extra fields, malformed IDs and excessive approval lists. The worker revalidates stored input and the referenced task.
- Idempotency key is required and bounded to safe ASCII. Repeating the same key/resource returns the original job. A different key cannot create a second active job for the same task.
- Enqueue passes `agent_runtime` through `SecurityAuthority`, so Emergency Stop blocks new jobs. At Stop time, queued and retry-wait jobs are cancelled; running actions remain subject to the existing tool-level check before each action. An external effect already in progress cannot be undone.
- A job does not grant approval. Sensitive steps still require exact, unexpired, single-use ApprovalRequest IDs and are rechecked/consumed by existing tool execution at runtime. Caller booleans and job state do not bypass approval.
- Existing tool registry allowlist, Windows app allowlist, path restrictions, daily limits, policy audit and append-only tool execution log are preserved.
- Job events contain lifecycle information and generic classifications only; exception details and job input are not logged by the new worker.

## Configuration

All settings use `ORBIT_` environment variables and have defaults in `backend/app/core/config.py`; examples are in the root `.env.example`:

| Setting | Default | Use |
|---|---:|---|
| `ORBIT_JOB_WORKER_ENABLED` | `true` | Enable lifespan worker. |
| `ORBIT_JOB_POLL_SECONDS` | `1` | Bounded idle polling delay (0.1–30 s). |
| `ORBIT_JOB_LEASE_SECONDS` | `120` | Claim lease; renewed during execution (10–3600 s). |
| `ORBIT_JOB_MAX_ATTEMPTS` | `3` | Upper bound used by retry-safe handlers (1–10). |
| `ORBIT_JOB_MAX_PENDING` | `100` | Owner pending/running/retry-wait admission cap (1–1000). |
| `ORBIT_JOB_RETRY_BASE_SECONDS` | `2` | Exponential retry base. |
| `ORBIT_JOB_RETRY_MAX_SECONDS` | `60` | Maximum retry delay, including jitter. |
| `ORBIT_JOB_SHUTDOWN_TIMEOUT_SECONDS` | `30` | Initial graceful drain wait before logging a long-running handler. |

Use one backend process for the intended globally sequential local worker behavior. Multiple API processes each start their own sequential worker; atomic claims still prevent duplicate ownership of one row, but multiple distinct jobs may run concurrently. Multi-process global concurrency limiting is not implemented.

## Tests and actual verification

Automated coverage added in `backend/tests/test_jobs.py` and `backend/tests/test_api.py` includes job persistence and idempotency, active task deduplication, terminal transition rejection, competing claims, expired lease no-replay recovery, retry delay/attempt cap, owner filtering, Emergency Stop cancellation and enqueue blocking, sensitive approval enforcement, committed claim visibility, graceful worker draining, append-only events, and authenticated API behavior.

Actual run results:

- Backend full suite at initial P2.2.2 delivery: **79 passed**. The final P2.2.2.1 remediation run passed 91; see the remediation report for its expanded adversarial regressions.
- Desktop Vitest: **18 passed** across 3 files using `npm.cmd test -- --configLoader runner`.
- Desktop TypeScript + production build: succeeded using `npm.cmd run build -- --configLoader runner` (Vite 6.4.6, 1,590 modules transformed).
- `git diff --check`: passed.

Default pytest temp/cache locations were inaccessible under the workspace sandbox, so pytest used a temporary directory under the workspace and disabled its cache provider. Vite’s default config loader hit the same sandbox’s parent-directory access denial; the runner config loader succeeded without changing project dependencies or Vite configuration.

## Limitations and remaining risks

- This is foundational durable execution, not a full scheduler. There is no scheduled job creation contract, cancel/retry endpoint, progress stream, desktop polling UX, retention policy, or job event API.
- Owner scoping is for the current single-owner deployment. It is not multi-user tenancy.
- The legacy synchronous execute endpoint remains and is not converted to enqueue semantics.
- External side effects cannot be exactly once. A crash after the side effect starts but before its result is committed leaves an ambiguous outcome. Current agent jobs fail closed and are not retried automatically; the user may need to inspect state and create a new plan. This is an uncertain outcome, not a claim of at-least-once delivery.
- Emergency Stop and worker cancellation cannot undo an already-started process launch or other blocking side effect.
- SQLite is local/single-host and serializes writers. Multiple backend processes can execute different jobs concurrently; keep one process for globally sequential behavior. No measured throughput/performance benchmark was run.
- Safe retry paths exist in the worker framework but no production job handler is marked retry-safe.
- The existing `AgentTask` objective and step payload remain in its original table under pre-existing behavior; this phase avoids copying those values into job logs or the new job payload.
- Native Windows/Tauri packaged acceptance and real workload contention tests remain outstanding.

## Remaining P2.2 phases

- **P2.2.3:** step-level progress persistence, startup/restart UX and operational recovery review.
- **P2.2.4:** explicit cancellation and user-driven retry/reconciliation design.
- **P2.2.5:** desktop job status/progress and error recovery UI.
- **P2.2.6:** hardening, crash-window, multi-process/SQLite contention and packaged Windows acceptance. Consider external infrastructure only if measured requirements justify it.

Stop here pending review; do not begin P2.2.3 without approval.

## P2.2.2.1 remediation addendum

See [the remediation report](P2_2_2_1_REMEDIATION_REPORT.md) for the complete six-finding disposition. Current changes also bind agent approvals to owner/task/step plus exact action/resource/payload, and additively migrate reservation and approval-binding columns. The worker checks both job generation and task reservation before tool dispatch; failed ownership is not automatically replayed. Queue capacity now uses SQLite `BEGIN IMMEDIATE`; handler input is copied and the job read transaction closes before handler invocation. Worker poll/heartbeat failures degrade health and use bounded retry. The authenticated worker status endpoint is available at `GET /api/v1/jobs/worker/status`.

Final P2.2.2.1 verification: backend full suite **91 passed**; desktop Vitest **18 passed**; TypeScript and production build passed with the Vite runner config loader; `git diff --check` passed after documentation updates. No exactly-once external execution guarantee is made.
