# P2.2.1 — Background Jobs and Agent Orchestration Audit

**Scope:** Read-only source audit of the ORBIT checkout. No application code, database schema, dependencies, or runtime security behavior were changed. This document reports source/test inspection; test suites were not run as part of this audit.

## Executive assessment

ORBIT has a persisted **agent plan record** and a synchronous multi-step executor. It does not currently have a durable background job engine. The existing `agent_tasks` row survives a restart, but there is no queue claim, worker, lease, heartbeat, retry schedule, cancellation token, idempotency key, startup recovery, or task-step table. `POST /agent/tasks/{task_id}/execute` runs the plan within the HTTP request and returns only after the loop ends.

For this single-user, local-first desktop application, the existing SQLite database is a suitable first durable queue backend. Add a small in-process worker only after a separate implementation approval, with explicit single-instance/lease semantics and security revalidation. Redis/Celery would add an always-running service, extra packages and a separate failure/persistence domain without a currently demonstrated requirement for distributed workers or high-volume queues.

## What exists

| Area | Status | Source evidence |
|---|---|---|
| Agent planning | Implemented, synchronous request | `backend/app/agents/orchestrator.py::AgentOrchestrator.plan` routes a planning prompt through `IntelligenceRouter`, falls back to `_heuristic_plan`, sanitizes tool names and derives approval requirements from `SecurityAuthority`, then inserts an `AgentTask`. `POST /api/v1/agent/plan` awaits planning before responding. |
| Persisted task data | Partial | `backend/app/models/entities.py::AgentTask` stores objective, status, serialized `steps_json`, summary, approval flag, and timestamps. No per-step rows, lease, attempt, schedule, cancellation-request, idempotency, or worker ownership fields exist. |
| Execution | Implemented inline only | `AgentOrchestrator.execute` loops over up to the serialized plan steps; `POST /api/v1/agent/tasks/{task_id}/execute` calls it synchronously. Each tool goes through `ToolRegistry.execute`; there is no queue/worker boundary. |
| Tool execution | Implemented, bounded | `backend/app/tools/registry.py::TOOL_SPECS` is a fixed allowlist; `_dispatch` only handles the registered tools. `launch_app` uses `backend/app/tools/application_launcher.py`; file tools check configured roots. There is no arbitrary shell tool. |
| Approval | Implemented for sensitive tools, separate from task | `AgentOrchestrator.execute` ignores caller boolean `approved`; it requires an approval ID per sensitive step. `SecurityAuthority` and `verify_and_consume_approval` validate exact action/resource/payload and consume approvals once. Task approval endpoint deliberately returns 409 when approval is required. |
| Authentication | Implemented at API boundary | `backend/app/main.py::enforce_api_token` protects all `/api/v1/` paths other than health and pairing verification using `require_owner_auth`. Agent routes also call `require_owner_auth` on approval/execute; plan/list rely on middleware. Current identity is one owner token or loopback owner, not multi-user task ownership. |
| Emergency Stop | Implemented for new authorization and persisted status | `backend/app/security/emergency_stop.py::trigger_emergency_stop` persists global stopped state, cancels planned/awaiting/running task rows and pending/approved requests, and writes an append-only `ToolExecution` event. `SecurityAuthority.authorize` checks Stop before zone authorization; execution checks at task and tool boundaries. It cannot reverse an external side effect already underway. |
| Audit | Partial but meaningful | `ToolRegistry._record` writes each tool outcome. `SecurityAuthority._audit` records policy decisions; `tool_executions` has SQLite no-update/no-delete triggers installed by `init_db`. Task lifecycle transitions themselves are not independently audited as a complete event history, and no worker attempt/lease events exist. |
| Desktop integration | Partial | `apps/desktop/src/pages/MemoryAndAgentsView.tsx` creates plans, requests exact approvals, executes and reloads the task list. `apps/desktop/src/services/api.ts` wraps those endpoints. UI `busy` is local to the current view/request; no progress stream, polling, background notification, durable cancellation control, or recovery interaction exists. |
| Scheduling | Missing for agent work | No scheduler or worker implementation was found. `scheduled_for` on `SocialPost` is a data field; it is not evidence of a scheduler. The application lifespan in `backend/app/main.py` initializes the DB and logs startup/shutdown only. |

## Execution and transaction lifecycle

1. Plan request passes through global owner authentication, and `AgentOrchestrator.plan` asks `SecurityAuthority` to authorize `agent_runtime` before invoking the router. It serializes planned steps into one `AgentTask` row and commits the plan.
2. User separately requests approval records for sensitive steps. Approval records are exact action/resource/payload-bound and single-use. The approve-agent-task endpoint does not itself approve actions.
3. Execute request loads the task, checks Emergency Stop, checks approval count, sets `running`, and processes steps inline. Each tool authorization occurs in `ToolRegistry.execute`; tool outcomes are committed to `ToolExecution`. The final task state and serialized steps are committed after the loop.
4. A caller can submit the same task concurrently: there is no atomic `planned → running` conditional update, lock, unique active execution row, or task lease. A second request may enter while the first request is executing. Sensitive approval single-use reduces replay for that specific approval, but does not make the full multi-step task idempotent.
5. On process exit, task rows remain in SQLite. There is no startup recovery. A crash can leave a task in `running` (or a partially executed plan with state not reflecting the completed tool side effect). Plan and task persistence is not equivalent to durable execution.

The database engine in `backend/app/core/database.py::create_db_engine` enables SQLite WAL and foreign keys, uses SQLAlchemy sessions, and creates existing tables additively. WAL allows readers alongside a writer, while SQLite still serializes writes. Current task code does not implement worker claiming or lock contention handling. Avoid holding a transaction open over model/provider or operating-system work in a future design.

## Agent orchestration boundaries

- The planner can produce several ordered steps, but there is no explicit dependency graph, branching, parallel execution, agent identity, agent-to-agent messaging, or handoff protocol.
- Model output is bounded to at most six steps and unknown tool names are nulled. Approval classification is recomputed using `SecurityAuthority`, rather than trusting the model's `requires_approval` field.
- Step arguments remain model-generated dictionaries and are validated at dispatch/tool boundaries rather than represented as durable typed step records. Tool specs and backend dispatch are the final allowlist.
- Context is the objective and planning prompt. There is no task-scoped memory snapshot, context reference policy, or explicit private-conversation linkage in `AgentTask`.
- A `tool: null` step becomes a manual/reasoning note. It is marked completed by the executor without external action.
- Consequential work still requires existing exact approval and tool policy gates. Background execution must preserve these gates at **execution time**, including after approval, delay, restart, cancellation, policy change, and Emergency Stop.

## Desktop/API contract

Observed endpoints are `POST /api/v1/agent/plan`, `GET /api/v1/agent/tasks`, `POST /api/v1/agent/tasks/{task_id}/approve`, and `POST /api/v1/agent/tasks/{task_id}/execute`. Direct tools use `POST /api/v1/tools/execute`; history is `GET /api/v1/tools/history`. Agent task listing/plan and the security middleware are owner-protected. The API does not expose cancel, retry, job status events, or worker health.

`AgentPlanRequest` accepts objective and a language value. `AgentTaskOut` returns the complete serialized plan, objective and summary. The view invokes execution from click handlers and waits on the HTTP call. This provides user-initiated foreground execution but not durable background UX.

## Reliability findings

| Capability | Finding |
|---|---|
| Durable enqueue | Not present. A planned task is stored, but an execution request is not represented as a separately claimed job. |
| Crash recovery | Not present. No startup scan, expired lease recovery, interrupted state, or reconciliation. |
| Duplicate prevention | Not present at task level. Approval IDs are single-use, but no task idempotency/claim guard exists. |
| Retry | Not present. Tool errors are recorded as failed; the task ends failed if any step fails. No retry classification, backoff, cap, or resume-from-step contract. |
| Timeout | No task-level timeout/cancellation/deadline. Provider adapters may have their own request timeouts, but those do not bound a whole agent task. |
| Cancellation | No user cancellation endpoint/control. Emergency Stop changes DB state and blocks future authorization; it cannot interrupt a currently executing blocking operation. |
| Failure visibility | Tool outcomes are audited and task summary reports step counts. Failure results are serialized; there is no structured per-step error category or recovery UI. |
| Concurrency | No per-task execution mutex or worker claim. SQLite serializes writes, but that is not a semantic duplicate-execution guard. |
| Resource lifecycle | No background worker lifecycle or graceful drain in FastAPI lifespan. Inline task work consumes request handling time and may be interrupted by client/server timeout. |

## Relevant existing tests

`backend/tests/test_api.py::test_agent_plan_approval_and_execute` checks a plan with a sensitive launch step, missing/forged approvals, and direct approval rejection. `backend/tests/test_security_authority.py::test_emergency_stop_global_and_persists_across_restart` checks persisted Stop and task cancellation; adjacent tests cover auth, approval replay, and daily policy concurrency. Existing tests do not establish durable worker restart recovery, task claim race behavior, cancellation of executing jobs, step-level replay safety, or scheduler correctness. These tests were inspected, not run in this audit.

## Confirmed gaps and conclusion

The key gap is not an absent task table. It is absence of a durable **execution lifecycle** around the current task: atomic claim, separate steps, worker ownership/lease, recovery, retry semantics, cancellation handshake, task-level audit events, and user-visible status. Keep the current planner/tool/security architecture and introduce that lifecycle incrementally around it.
