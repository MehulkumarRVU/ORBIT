# P2.2.1 — Background Jobs Security Review

**Scope:** Read-only review of source and existing tests. No application security behavior was changed. This is an architecture risk review, not a new penetration test; tests listed below were inspected but not executed.

## Security boundary summary

The current tool execution path has strong centralized controls: owner API authentication, a fixed tool allowlist, `SecurityAuthority`, exact server-side approvals for Yellow Zone actions, a persistent Emergency Stop, bounded daily policies, allowlisted application launch and approved path checks. A durable worker must call these same controls at the moment of action. Queue persistence cannot be treated as authorization.

Existing important components:

- `backend/app/main.py::enforce_api_token` applies `require_owner_auth` to protected `/api/v1` routes. `backend/app/security/auth.py::require_owner_auth` supports a configured owner token or local loopback mode. This is a single-owner trust model, not per-user tenancy.
- `backend/app/security/authority.py::SecurityAuthority.authorize` checks Emergency Stop first, blocks Red Zone, requires exact approval or active daily policy for Yellow Zone, and audits decisions.
- `backend/app/security/approvals.py::verify_and_consume_approval` binds action, resource, canonical payload and hash, checks expiry/status, and atomically consumes approved requests.
- `backend/app/security/emergency_stop.py::trigger_emergency_stop` persists the global mode, cancels planned/awaiting/running agent tasks and outstanding approvals, and appends a tool audit event. It cannot undo work already started outside the database.
- `backend/app/tools/registry.py::ToolRegistry.execute` checks `SecurityAuthority`, resolves only `TOOL_SPECS`, records outcomes and catches dispatch failures. File tools restrict paths; app execution delegates to the explicit app allowlist.
- `backend/app/core/database.py::init_db` installs SQLite triggers preventing updates/deletes to `tool_executions` for initialized databases.

## Threats and required controls

| Threat | Current evidence/risk | Required control before durable worker release |
|---|---|---|
| Unauthenticated job enqueue/read/cancel | Global middleware protects API routes; plan/list rely on middleware and execute/approve also use dependency. | Keep owner auth on every new route, including worker health/status. Test missing token, bad token, non-loopback and allowed loopback modes. Do not expose an unauthenticated queue API. |
| Forged plan or arguments in durable storage | Plan JSON is generated/normalized and tool names are nulled if unknown, but a future persistent payload can be altered or malformed. Current dispatch boundaries remain final checks. | Revalidate task row, step schema, tool allowlist, argument types/limits and current policy on every load/step. Never trust serialized `requires_approval` or caller `approved`. |
| Replay or duplicate side effect | Exact approvals are single-use, but `AgentOrchestrator.execute` has no atomic task claim or idempotency guard. Two execute requests can race. | One conditional claim/lease and idempotency key. Approval consumption still happens at the action boundary. Define unknown outcome handling after crash; do not automatically replay non-idempotent steps. |
| Approval becomes stale or mismatched | Approval is exact action/resource/payload-bound and single-use. Current executor pairs provided IDs by list order with sensitive steps, then ToolRegistry checks exact binding. | Persist a binding for each step, validate exact expected IDs and validated arguments at execution. Recheck expiry/status immediately before tool side effect. Any changed step requires fresh approval. |
| Emergency Stop race | Stop is global and central authorization runs before tool dispatch. Stop updates task statuses, but cannot terminate an already-running blocking step. | Check Stop before claim, before each step, and inside existing SecurityAuthority for every tool. Make cancellation cooperative. Record whether an in-flight action completed; do not claim rollback. Stop wins over queued work and prevents next step. |
| Daily policy changes after enqueue | `try_consume_daily_policy` atomically updates count, while task plans may wait. | Do not consume quota at plan/enqueue. Evaluate current policy at execution. Revoke/disable must block future step execution. Ensure retries do not consume quota repeatedly without explicit semantics. |
| Privilege expansion through “agent” orchestration | Current registry is allowlisted and planner output is capped; no agent-to-agent or shell tool is present. | Preserve `ToolRegistry` as sole tool dispatch. No worker shell, arbitrary subprocess, dynamic import, plugin discovery, or agent-to-agent action path. A screenshot or model output never grants automation authority. |
| Sensitive data exposure in queue and logs | Task objective, `steps_json`, `ToolExecution` input/output are persisted; tool audit sanitizes credential-like material, but task records themselves are not described as encrypted and do not have task-specific redaction. | Persist minimum necessary bounded data; redact credentials before task events/logs. Do not place API secrets, full private conversations, screenshots, or raw model context in queue payloads. Restrict DB file ACLs using existing local deployment assumptions. |
| Audit gaps/tampering | Tool/policy events are appended and SQLite triggers prohibit mutation/deletion. Task lifecycle lacks an event history, and SQLite file access by an administrator can alter/drop triggers. | Add redacted lifecycle events for enqueue/claim/approval/cancel/retry/recovery/result. Preserve append-only triggers and test initialized schema. Describe audit as local application-level protection, not tamper-proof against host/database administrator. |
| Worker process lifecycle | FastAPI lifespan currently initializes DB and logs shutdown only. No worker loop/drain exists. | Start one worker only after DB initialization; stop claim loop during shutdown; close worker-owned sessions; bound shutdown wait. Do not start work before security state is loaded. |
| Resource exhaustion/denial of service | No queue rate/size controls or retained task cap are evident; objectives allow up to 2,000 characters and planner returns up to six steps. | Bound pending queue length, objective/step/result sizes, polling, attempts, job duration and retention. Owner auth is not itself a resource limit. Avoid unbounded provider retries or a tight worker poll loop. |
| Cross-task/context leakage | AgentTask has no owner/conversation/private context foreign key. Current app is single-owner and objective-only. | Keep this explicit single-owner model or introduce owner/task scoping before multi-user support. If conversation context is later added, enforce private conversation isolation and prevent context reuse across task IDs. |

## Existing behavior and nuanced risks

- `AgentOrchestrator.execute` sets the task to `running` in the ORM but does not explicitly commit a claim before step execution. Tool logging commits during each dispatch, which may flush associated session changes; this is not a deliberate claim protocol and does not prevent duplicate requests.
- The task is fetched by ID without a per-task atomic transition. The shared owner boundary means current users are all the owner, but it does not stop two authenticated requests from executing the same task concurrently.
- `ToolRegistry.execute` catches dispatch exceptions and records them as failed. There is no retry. The current task step status and outcome are finally written as a group after the loop, so crash consistency between side effect and task step status is uncertain.
- Emergency Stop updates task rows and `SecurityAuthority` denies subsequent tool actions. An OS process launch or other operation that already passed authorization cannot be reliably recalled. This same limitation applies to a future worker.
- Direct tool execution is synchronous too. Moving it into a worker should not create a bypass path or broaden who can invoke it.
- `AgentTask` fields do not include a user/owner identifier. This is consistent with current single-owner architecture, but not enough for a future multi-user service.

## Security acceptance gates for P2.2 implementation

1. Every queue-facing endpoint is authenticated and tested in configured-token and loopback modes.
2. Only validated, registered tools can run; no LLM-controlled action is executed without `SecurityAuthority` and `ToolRegistry`.
3. Exact approvals stay single-use and payload-bound; delayed jobs revalidate them at execution time.
4. Emergency Stop persists across restart and prevents claim and every subsequent action; queued work is cancelled. In-flight non-interruptible work has honest terminal reporting.
5. Daily quotas remain atomically enforced and reflect actual policy at execution time.
6. Concurrent duplicate enqueue/execute and simultaneous worker claims produce a single active attempt. Crash after side-effect-before-result does not cause silent blind replay.
7. Tests verify sensitive values/screenshots/private conversation text do not enter queue payloads, audit, or logs.
8. Audit events cover every lifecycle transition and retain the current append-only tool-log behavior.
9. Cancellation, retry and recovery endpoints are explicit owner actions and have strict allowed state transitions; no client-side abort is mistaken for a worker cancellation.
10. No Redis/service/dependency is added unless an approved requirement demonstrates why SQLite cannot satisfy measured workload.

## Risk rating

**Current risk:** Medium for present foreground, user-triggered local execution; existing authorization boundaries are substantial, but task-level concurrent duplicate execution and interruption semantics are not controlled. The present app does not claim durable background execution.

**Risk if background work were enabled without the above controls:** High. Durable queueing can execute after a user navigates away, after a delay/restart, or under changed policy. The most material failure mode is replay or continuation of a partially completed task without current authorization and reliable reconciliation.

**Recommended posture:** Do not enable background execution until atomic claim, execution-time reauthorization, Stop checks, approval binding, cancellation/recovery states, idempotency policy and tests are implemented and reviewed. No source changes were made in this audit.
