# P2.2.4.4 — Multi-Agent Delegation Architecture Audit

**Phase:** Architecture audit and design only. No delegation implementation is authorized by this document. P2.2.4.5 remains gated on explicit approval.

## Executive assessment

ORBIT has controlled agent definitions and execution identities, but remains a single-agent executor. `AgentOrchestrator.plan()` chooses tools for one `AgentTask`; `execute()` walks its steps sequentially. `JobWorker` claims one SQLite job at a time and calls a fixed `agent_task_execution` handler. There is no child-task relationship, delegation service, dependency graph, parent wait/resume state, or child progress contract.

The existing SQLite worker is sufficient for bounded sequential delegation in the current single-process deployment if parent work yields its lease before children run, all child creation is transactional/idempotent, and parent resumption is checkpointed. The orchestrator cannot currently resume safely after an arbitrary step: it persists step results only at the end of a run, and job retries for AgentTask work are conservative because side effects may be uncertain. Durable parent-child execution therefore requires an explicit checkpoint and wait/resume design before enabling delegation.

No Redis, Celery, parallel inference, or additional provider is justified. Keep a single inference slot on the current laptop. Treat model-generated delegation requests and child results as untrusted input.

## Existing architecture inspected

| Area | Actual implementation | Delegation relevance |
|---|---|---|
| Registry | `backend/app/agents/registry.py::AgentDefinition`, `AgentRegistry`, `definition_fingerprint`, `pin_definition_version` | Controlled versions and immutable local ID/version fingerprints exist. No delegation capability or allowed-child-agent set exists. |
| Task planning/execution | `backend/app/agents/orchestrator.py::AgentOrchestrator.plan/execute` | Creates a single task and sequentially dispatches steps. Root capability intersection begins with known capabilities. Execution creates one `AgentExecution`, with `parent_execution_id=None`. No resumable checkpoint. |
| Execution identity | `backend/app/models/entities.py::AgentExecution` | Owner, agent/version/fingerprint, privacy ceiling, task/job, status, and nullable parent ID exist. The current parent ID column has no FK. |
| Task identity | `AgentTask` in `entities.py` | Has owner/agent/version/fingerprint/privacy, lease reservation, latest execution ID, and serialized steps. No parent task/delegation field. |
| Tool boundary | `backend/app/tools/registry.py::ToolRegistry.execute` | Validates the internal run/task identity and capability ceiling, then invokes `SecurityAuthority`, fence, and allowlisted dispatch. `ToolExecution.agent_execution_id` is nullable and indexed. |
| Authorization | `backend/app/security/authority.py::SecurityAuthority`, `backend/app/security/approvals.py` | Central Emergency Stop, zone, exact approval, and daily policy checks. Task approvals bind owner/task/step/action/resource/payload but not a delegation edge or run identity. |
| Provider privacy | `backend/app/intelligence/router.py::IntelligenceRouter` | Enforces `local_only` at dispatch; rejects absent/invalid ceiling. Task privacy is persisted; private chat is locally forced. Context grants do not exist. |
| Durable jobs | `backend/app/jobs/service.py::JobService`, `backend/app/jobs/worker.py::JobWorker` | SQLite, serialized capacity checks, unique idempotency/active resource constraints, atomic claims, leases/fencing, recovery, cancellation, retries, and one sequential worker. Existing states have no waiting-child/approval state. |
| Task reservation | `backend/app/agents/task_reservation.py` | Fenced ownership token/generation and expiry prevent sync/background overlap. Reservation duration tracks the job lease. Parent yield/resume will need explicit release/reacquire behavior. |
| API | `backend/app/api/v1/tools_and_agents.py` | Authenticated plan/task/job routes; parent execution IDs are not accepted for creating work. Job payload currently names one task and approval IDs only. |
| UI | Desktop `MemoryAndAgentsView` and API types | Displays single tasks/jobs. No parent/child graph, child approval, or tree cancellation UX. |

The existing `AgentExecution.parent_execution_id` is nullable but not a foreign key. This review proposes a separate canonical delegation-edge table with enforced references, keeping the old column as a denormalized compatibility/correlation value. SQLite cannot add an FK to the existing column without rebuilding the table, which conflicts with the additive-migration requirement.

## Confirmed gaps

1. No internal delegation request contract or service; agent IDs from a future request need registry and parent policy validation.
2. No persisted parent-child edge, idempotency key, child count/depth, or cycle check.
3. No effective capability snapshot on an AgentExecution from which to derive a child ceiling. Current capability intersection is recomputed from the root known-capability set.
4. No per-agent delegation capability or allowed-child-agent policy. Agent registry entries currently define tool categories, not delegation rights.
5. No durable parent `waiting_children` state or safe parent resume. Current worker handler treats non-completed task status as failure; there is no resumable execution ID in job payload.
6. No durable approval waiting. Existing jobs do not park and resume when exact ApprovalRequests are approved; a child with unapproved sensitive steps cannot be treated as an ordinary successful handler result.
7. Task steps are not durably checkpointed after each successful tool operation. A crash after an external side effect but before final task write leaves uncertain outcome; automatic replay is unsafe.
8. Cancellation applies to jobs/task execution but has no descendant traversal/cascade.
9. No child context grant or result-provenance contract. Current agent context is `none`; memory and conversation data should remain unavailable until separately granted.
10. Tool audit records now link to one AgentExecution, but parent/child lineage is only as reliable as persisted execution/edge references. Execution rows must remain retained because of the known append-only FK/delete interaction.

## Current security baseline

Preserve these actual boundaries:

- Authenticated API paths derive the stable singleton owner; current deployment is not multi-tenant.
- `JobService.create_agent_execution()` validates task ownership, checks Emergency Stop, serializes queue-capacity/idempotency/enqueue with SQLite `BEGIN IMMEDIATE`, and uses an owner-scoped unique idempotency key.
- `JobWorker` claims atomically, increments an ownership generation, renews a lease, and checks its fence before tool dispatch and state finalization. Recovery is bounded and iterative.
- `AgentTaskReservation` prevents synchronous and background overlap and releases only matching ownership.
- `ToolRegistry` remains the only dispatch boundary; tool categories do not grant authority. SecurityAuthority performs current policy/approval/Emergency Stop checks.
- Sensitive tool approvals bind owner, task, step, exact action/resource/payload, and are single use. They do not bind delegation identity yet.
- DailyPolicyLimit is checked at consequential tool authorization; a child must use the same owner quota path.
- `local_only` is enforced at actual provider dispatch. Private conversation context forces local. No agent conversation/memory context is currently attached.
- `ToolExecution` and `BackgroundJobEvent` append-only triggers protect updates/deletes. Do not add execution-history pruning.

## Recommended target in brief

Use a `Delegation` edge record as the canonical parent-child relationship. It references the parent execution, child task, child job, and later child execution, all scoped to the same owner. The orchestrator derives the parent execution ID from its persisted, currently fenced run; the caller never submits it. A unique `(parent_execution_id, parent_step_id)` plus a canonical request hash makes a delegation step idempotent and detects changed retries.

Initially allow only sequential children. The parent job enters a non-claimable `waiting_children` state, releases its lease and AgentTask reservation, and persists the next-step checkpoint. A child job is then claimed by the same worker. Once the child reaches a terminal state, a short CAS transaction either requeues the same parent job for resume or terminalizes the parent according to an explicit failure policy. Startup reconciliation finds terminal child edges whose parent has not been resumed and repeats the idempotent CAS; it does not rerun completed child side effects.

Parent and child effective tool categories and individual action allowlists are intersected with the child's registered ceilings and current global policy. Approval is child/task/step/run/delegation-bound; a parent approval never grants a child action. Child output is untrusted data. Context defaults to none and can only be projected through a bounded explicit grant; private context always narrows routing to local-only.

## Proposed bounded defaults for design review

These are conservative initial ceilings, not measured production limits:

| Limit | Proposed initial value | Enforcement point |
|---|---:|---|
| Delegation depth | 2 edges below root | Transactional ancestry/depth validation in DelegationService |
| Children per parent execution | 3 | Unique edge count under serialized SQLite write transaction |
| Total descendants per root execution | 8 | Count edges for root in the same transaction |
| Concurrent running executions | 1 | Existing single worker; never create parallel inference |
| Active jobs in delegation tree | 12 | Tree admission check; also retain global `job_max_pending` ceiling |
| Delegations per owner/day | 10 | `DailyPolicyLimit` action `agent_delegate`, atomically consumed with child creation |
| Child input/context projection | 4,000 Unicode characters total initially | Schema validation after secret redaction and owner-scoped grant resolution |
| Child wall-clock limit | 300 seconds, bounded by existing 900-second job ceiling | Fenced cooperative timeout; no claim of hard OS cancellation |
| Parent total wall-clock | Existing job ceiling (900 seconds) across resumptions | Persist deadline in logical execution/edge state, not reset on resume |

Counts must include waiting children/approvals where relevant. Queue limits and `agent_delegate` daily policy are separate: queue capacity limits outstanding work; daily budget limits user-triggered delegation volume. Missing/disabled delegation policy fails closed.

## Threat model summary

Primary threats are malicious or malformed model-produced child requests, prompt injection in child output, accidental parent ID spoofing, replayed request keys, depth/child-count abuse, permission or provider widening, cross-owner identifiers, stale worker dispatch, cancellation/Emergency Stop races, and false audit lineage. Defenses are server-derived parent identity, immutable definition fingerprints, transactionally enforced edge uniqueness and budgets, owner-scoped foreign keys/queries, exact run/edge binding, permission/privacy intersections, ToolRegistry/SecurityAuthority rechecks, lease fencing, bounded cooperative cancellation, and append-only audit retention.

Already-started external operations cannot generally be rolled back. A lost lease or stop signal must prevent subsequent dispatch and prevent stale state writes; it cannot certify cancellation of an OS/provider operation already accepted.

## Proposed implementation sequence (not authorized here)

1. **4.5-A — Data contract and additive persistence:** delegation edge, run policy snapshot, step checkpoint schema, migration/idempotency/index tests. Delegation stays disabled.
2. **4.5-B — Secure transactional child admission:** derive parent internally; enforce registry/version, allowed-child capability, owner, depth/count/budget/idempotency/privacy; create edge/task/job atomically. Test denial and races. No child execution yet.
3. **4.5-C — Sequential child execution and durable parent yield/resume:** add waiting states, checkpointed parent resume, lease/reservation release and reacquisition, child completion CAS, restart repair. Keep one worker and one inference slot.
4. **4.5-D — Approval, cancellation, and Emergency Stop propagation:** child-bound approval lifecycle, parent/child cancellation CAS, bounded descendant sweeps, stale-worker and stop race tests.
5. **4.5-E — Context grants and result contracts:** initially typed input only; separately audited minimal grant kinds and size bounds if authorized. Treat all child output as untrusted.
6. **4.5-F — Adversarial verification and UX contract:** migration/recovery tests, audit chain checks, failure/partial states, owner isolation, and UI behavior design before UI implementation.

Each milestone needs its own authorization, focused tests, full regression, documentation, and independent review where specified. No step implies parallel inference.

## Unresolved design decisions

1. Whether a root task must include an explicit `delegation_enabled=true` owner choice (recommended: yes; default false) and whether existing UI gets this opt-in before implementation.
2. Whether child failure is fail-fast for the parent (recommended default) or may continue remaining siblings; if partial, define the exact parent status/result contract.
3. Whether child outputs may be passed to the parent as a bounded typed result by default or require a separate grant (recommended: typed result only, clearly marked untrusted).
4. How durable human approval events should wake a `waiting_approval` job without approval/worker races. The current system does not provide this lifecycle.
5. Whether delegation depth means edges below root (recommended: max 2) and whether delegation is allowed from a child at depth 1.
6. The baseline `agent_delegate` daily policy row/default and the user-facing way to inspect/change that limit.
7. How a future `ToolExecution` FK deletion action should align with append-only records. Existing behavior blocks deletion; retain all run/tool history in this milestone.
8. Whether a child can invoke only a fixed approved child-agent list from the parent definition (recommended) or any enabled registry entry that falls under capabilities (not recommended).

## Audit conclusion

Sequential delegation is feasible on SQLite within the current hardware constraints, but only after durable step checkpoints, parent wait/resume, approval waiting, transactional child admission, and explicit permission/privacy snapshots are designed together. The current worker must not hold a parent lease while waiting for a child. No source changes or delegation implementation were made. Wait for explicit approval of the design and separately authorize implementation milestones.
