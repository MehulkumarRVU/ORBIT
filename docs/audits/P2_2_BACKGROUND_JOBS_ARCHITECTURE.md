# P2.2.1 — Background Jobs Architecture Recommendation

**Decision:** Evolve the existing SQLite-backed task records into a small durable local job engine, using a single in-process worker initially. Keep `AgentOrchestrator` as planner/domain orchestration and `ToolRegistry` as the allowlisted action boundary. Do not add Redis/Celery in this phase.

## Target architecture

```text
Tauri/React owner UI
  ├─ POST plan / enqueue (owner authenticated; explicit user action)
  ├─ GET task + step state (owner authenticated)
  └─ POST cancel / retry (owner authenticated; state checked)
            │
FastAPI route/service ── SQLite transaction: durable task + ordered steps
            │                            │
            └─ lifespan-managed local worker (one active claimant)
                   ├─ atomic claim + lease/heartbeat
                   ├─ recheck Emergency Stop and task state
                   ├─ re-authorize each tool through SecurityAuthority
                   ├─ enforce exact per-action ApprovalRequest
                   ├─ run bounded allowlisted ToolRegistry action
                   └─ persist step/job outcome + append audit event
```

The request that enqueues work should commit durable state and return a task identifier promptly. Worker execution must not share a SQLAlchemy `Session` with the API request. Keep transactions short and do not hold a DB lock during Ollama, cloud-provider, or operating-system calls.

## Persistence model (proposal only; no schema changed)

### Job/task lifecycle

Retain `AgentTask` identity and existing fields for compatibility, while defining a documented status state machine. Proposed states: `planned`, `awaiting_approval`, `queued`, `running`, `cancel_requested`, `cancelled`, `retry_wait`, `completed`, `failed`, `interrupted`. Existing statuses remain readable; migration maps no historical rows destructively. Add fields or a dedicated job row for `available_at`, `attempt_count`, `max_attempts`, `lease_owner`, `lease_expires_at`, `heartbeat_at`, `cancel_requested_at`, `idempotency_key`, `last_error_code`, and version/update sequencing. Only one representation of authoritative status should exist.

### Steps and events

Move from opaque mutable `steps_json` to an additive ordered `AgentTaskStep` table (or first introduce a typed validated JSON compatibility layer if migration cost argues for staging). Store task ID, ordinal, allowlisted tool name, validated arguments, approval reference(s), state, attempt, timestamps, and redacted result/error. Keep objective/result text bounded and redact secrets. Add append-only `AgentTaskEvent` only if task lifecycle audit is required separately from existing tool audit; avoid duplicating all tool logs. Use FK/cascade policy deliberately and preserve audit records if task records are deleted.

Persist only data necessary to perform the action. Do not serialize full conversation history, credentials, image bytes, or unrelated memory into a job payload. Re-resolve any permitted task context under the existing private-conversation and memory rules at execution time.

## Claiming, execution and recovery

- Start exactly one worker per backend process in FastAPI `lifespan`; startup validates persisted state and begins a bounded polling loop. Shutdown stops claiming new work and gives the active step a short drain window. Do not claim that an uninterruptible OS/provider call can be safely killed.
- Enqueue uses an idempotency key scoped to owner/action intent. Repeated UI submissions with the same key return the existing job. Use a conditional atomic state transition (`queued → running`) and an expiring lease; uniqueness/claim and status update happen in one short transaction. A process-local asyncio lock can avoid duplicate work inside one process but is not the persistence guarantee.
- Commit claim and lease, close transaction, then invoke a step. Renew lease for long local inference where practical. Persist a step result before advancing. On startup, expired leases become `interrupted` or `retry_wait` only if the step is explicitly safe to repeat; otherwise mark for user review.
- Bound worker concurrency to one initially, appropriate for SQLite and the 16 GB/CPU-constrained local setup. Keep queue polling/backoff modest and configurable. SQLite WAL helps read/write coexistence, but writers remain serialized; short transactions are essential.
- Retries are opt-in per operation. Retry only classified transient failures, with exponential backoff + jitter, a low cap, and a visible attempt count. Never automatically retry a consequential, non-idempotent side effect such as launching an application or any future email/post action without a reconciliation/idempotency design and current approval. A failed unknown outcome after crash becomes `interrupted` and asks the user to inspect it.
- Cancellation is cooperative: persist `cancel_requested`, check it between steps and before each tool authorization. Emergency Stop remains an immediate global veto at each authorization boundary and cancels queued/eligible jobs. In-flight side effects may finish; their outcomes must be recorded accurately. Do not present `cancelled` as proof that an already-started side effect was undone.

## Security and agent boundaries

1. Keep owner authentication on every queue/status/mutation route; enforce owner-only task visibility. Single-owner deployment remains the current tenancy model.
2. Treat a queued plan as untrusted persisted input. Validate row state, plan schema, step count, arguments, tool allowlist and approval linkage when a worker loads it.
3. Route every action through `SecurityAuthority` and `ToolRegistry` at execution time. Never trust a persisted `approved` boolean, frontend flag, LLM decision, old authorization result, or worker message.
4. Approval request must bind to the exact current action, resource, and validated payload. Verify it is approved, unexpired, not consumed/cancelled, and consume atomically immediately before side effect. If a plan/payload changes, require a new approval.
5. Check Emergency Stop before claim, before every step, and at the existing tool authorization boundary. A Stop race after one action began does not authorize the next action.
6. Re-evaluate enabled daily policy limits at execution time. Do not reserve a daily quota at enqueue and then silently execute after policy revocation. Ensure one approved action consumes only the correct count.
7. Keep tool allowlist, path-root checks and explicit app allowlist unchanged. A screenshot/task context never authorizes automation. No unrestricted shell, arbitrary command, cloud image, or autonomous agent-to-agent execution.
8. Audit enqueue, claim, approval failure, start, retry, cancellation request, completion/failure and recovery with redacted payloads. Preserve `tool_executions` append-only behavior. Avoid objective/argument secrets in ordinary logs.

## API and UI evolution

Recommended staged contract:

- Existing plan endpoint stays compatible and returns a durable task.
- Add explicit enqueue (or make a clearly versioned execute request enqueue) returning `202 Accepted` plus task ID and status. Do not unexpectedly change current synchronous semantics without API/client migration.
- Add task detail/list status with step summaries, attempts, safe errors and timestamps; never expose secrets or internal stack traces.
- Add cancel request and explicit retry endpoints guarded by allowed state transitions. Retry must not silently repeat an unknown side effect.
- Desktop presents queued/running/blocked/retry/error states and refreshes with bounded polling first; SSE/WebSocket is optional only if polling is insufficient. UI abort must not be represented as cancellation unless the persisted job state confirms it.
- Keep exact approval UI. A task remains blocked until each required action has an exact approved server-side record.

## SQLite vs alternatives

| Option | Fit for ORBIT now | Cost/risk |
|---|---|---|
| SQLite job table + local worker | Recommended. Existing persistence, local-first setup, low idle resource use, no service install, and current workload appears small and single-owner. | Requires correct atomic claim/lease/recovery design; SQLite has one writer at a time and is not a multi-host queue. Must test lock/busy behavior and avoid long transactions. |
| Redis + Celery | Not justified today. Useful if ORBIT later needs multiple worker processes/hosts, sustained parallel throughput, mature routing/monitoring, or queue isolation from the API process. Celery provides retry and delivery controls, but retry/redelivery still needs idempotent task design. | Redis service lifecycle, persistence/configuration, memory, network/auth boundaries, dependencies, deployment/Code Integrity review, and a new private payload channel. Redis durability depends on its persistence configuration. It does not solve exact-once external side effects. |
| SQLite-backed RQ/ARQ/Dramatiq-like lightweight engine | Evaluate only if a vetted package materially reduces maintenance while retaining local SQLite compatibility. | Additional dependency/compatibility and operational behavior must be audited. Current project needs are small enough to start with a narrow internal worker abstraction. |
| OS task scheduler | Not appropriate for ordinary short agent steps. Could later support explicit user-approved scheduled wakeups, but Windows session/credential and Code Integrity constraints need separate design. | OS-specific lifecycle, permissions, packaging, and user session behavior; not a replacement for job state or tool authorization. |

SQLite WAL permits readers and a writer to coexist, but SQLite still serializes writes. Celery documents retry/redelivery controls and also cautions that task idempotency remains application responsibility. These properties support the above tradeoff, not a claim of exactly-once execution. References: [SQLite WAL](https://www.sqlite.org/wal.html), [SQLite isolation](https://www.sqlite.org/isolation.html), [Celery task delivery and retries](https://docs.celeryq.dev/en/stable/userguide/tasks.html), [Redis as Celery broker/result backend](https://redis.io/docs/latest/integrate/celery/).

## Proposed implementation phases (approval required)

1. **P2.2.2 — Durable lifecycle design and migration:** define state transitions, typed step contract, additive schema/migration and compatibility mapping; no worker dispatch yet. Review migration against existing SQLite files and backups.
2. **P2.2.3 — Single-worker queue:** enqueue/atomic claim/lease, bounded sequential execution, startup recovery, graceful shutdown, per-step outcomes; keep current SecurityAuthority and tool dispatch.
3. **P2.2.4 — cancellation and idempotency:** cooperative cancellation, safe retry classes, duplicate submission prevention, interrupted-unknown-outcome handling and audit events.
4. **P2.2.5 — desktop job UX:** durable progress, status recovery after restart, clear cancel/retry semantics and actionable errors.
5. **P2.2.6 — hardening/acceptance:** race, crash, Stop, approval, quota, migration, performance and packaged Windows testing. Consider Redis only after measured SQLite contention or multi-host requirements.

## Test strategy

- **Unit:** legal state transitions; step schema and allowlist validation; idempotency key behavior; safe retry classification; redaction; cancellation state decisions.
- **SQLite integration:** commit visibility after process/engine recreation; concurrent claims yield one claimant; lease expiry and recovery; writer busy/rollback behavior; transaction boundaries; additive migration from a copy of a legacy database; foreign-key and audit immutability.
- **Security regression:** unauthenticated queue/status/cancel/retry denied; task owner boundary; Emergency Stop before claim and between steps; stop/resume restart behavior; stale/mismatched/consumed approval rejection; policy revocation and quota enforcement; allowlist/path checks; no task payload to cloud provider unless separately allowed by existing policy (screen content excluded entirely).
- **Reliability:** simulate worker crash before side effect, after side effect but before result commit, during safe step and during non-idempotent step; verify no false exactly-once claim and no blind replay. Test timeouts, malformed persisted JSON, provider unavailable, SQLite busy, shutdown drain and one-step/partial-step failure reporting.
- **API/desktop:** 202 task state contract, repeat submit, list/detail refresh after restart, status transitions, cancel request, retry requiring user intent, auth failures, stale approval state, loading/recovery/error UI, no false success.
- **Performance/acceptance:** single-worker queue with Ollama load on target laptop, DB file/WAL growth, poll overhead, RAM, and foreground API responsiveness. Measure before increasing concurrency.

## Migration and backward compatibility

`init_db` currently uses `Base.metadata.create_all` plus hand-written additive SQLite alterations; it is not a general versioned migration framework. Any new tables/columns need a deliberate migration path tested against an existing database copy. Keep existing task IDs and read old `steps_json` records; do not delete or reinterpret historical tasks. Avoid changing current endpoint behavior in place without coordinating `apps/desktop/src/services/api.ts` and `MemoryAndAgentsView.tsx`. Back up the SQLite DB before migration and define rollback behavior for partially added fields/indexes. An old task with an ambiguous `running` state must never be auto-replayed as if no side effect occurred.

## Exact recommendation mapping

| Recommendation | Reference files and current implementation | Adaptation, concerns and priority |
|---|---|---|
| Put a durable queue/lease around the existing agent executor | ORBIT: `backend/app/agents/orchestrator.py::execute`, `backend/app/models/entities.py::AgentTask`, `backend/app/core/database.py::create_db_engine`, `backend/app/main.py::lifespan`; current execute is synchronous with no worker/claim. No external repository is copied. | Reuse SQLite, SQLAlchemy session factory and existing tool/security services; add state/lease data additively. SQLite serialization requires one worker initially and short transactions. **High / P2.2.2–2.2.3.** |
| Re-authorize each step and keep approval single-use | ORBIT: `SecurityAuthority.authorize`, `verify_and_consume_approval`, `ToolRegistry.execute`, `trigger_emergency_stop`; current exact gate exists and should remain the worker boundary. | Adapt existing gate without moving approval into the UI/queue. Stale approval/Stop races require execution-time checks. **Critical / required in first implementation.** |
| Add idempotency and interruption state before retries | ORBIT: current `AgentTask` and `ToolExecution` have no task key/attempt lease; tool audit captures individual outcomes only. | Add a per-submission key, structured attempts and `interrupted` review state; never promise exactly-once external effects. No extra service dependency. **High / P2.2.2–2.2.4.** |
| Provide durable status and cooperative cancellation UX | ORBIT: `tools_and_agents.py`, `api.ts`, `MemoryAndAgentsView.tsx` currently submit inline requests; no cancellation API or progress events. | Add authenticated status/cancel endpoints and bounded UI polling after queue semantics exist. Cancellation is between steps; running OS/provider work may finish. **Medium / P2.2.4–2.2.5.** |
| Defer Redis/Celery | ORBIT current architecture and hardware: local SQLite, single owner, local app, no distributed-worker requirement. External references: official Celery task docs and Redis integration docs linked above. | Revisit only with measured DB contention, multi-host workers, or concrete throughput/monitoring need. Additional service and payload security expand operational surface. **Low now; decision gate later.** |
