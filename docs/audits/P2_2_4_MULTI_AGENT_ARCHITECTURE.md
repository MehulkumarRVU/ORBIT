# P2.2.4.1 — Multi-Agent Architecture Recommendation

**Decision:** Preserve the existing single-agent path. Add delegation as a persisted, owner-scoped, sequential graph on the current SQLite worker. No Redis/Celery, new provider, model download or dependency is justified by current requirements. Design only; no implementation authorized.

## Components

### Versioned agent registry

Each server-side definition has stable ID, description, enabled/retired state, version, ToolRegistry capability IDs, provider/model allowlist, privacy ceiling, typed input/output schema, step/runtime/result budgets and resource class. Persist the exact version in every run. A definition is configuration, not an authorization principal or permission grant.

### Delegation graph

Persist owner-scoped parent/child task or run records and delegation edges with agent ID/version, dependency/status, idempotency key, effective capability snapshot/hash, explicit context grant references, bounded result and timestamps. Use unique keys to prevent duplicate child creation and indexes for owner/parent/status scans. A child cannot exist without its graph edge and audit event. Keep old `AgentTask` and `agent_task_execution` job semantics compatible.

### Delegation service and execution context

One service validates current parent ownership/fence, enabled definition, inputs, cycle/depth/count, idempotency, budget and privacy before transactionally persisting child/edge/job. It derives immutable execution context from database state; request or prompt agent IDs are never authoritative. `JobWorker` remains the durable scheduler, `AgentOrchestrator` coordinates a task, `ToolRegistry` stays the only tool boundary, and SecurityAuthority remains final authorization authority.

Effective rights are the intersection of owner grant, parent effective capabilities, child definition capabilities and current global policy. The set cannot expand down the tree. Exact approval must bind owner, parent, child, definition version, step, action, resource and payload. Existing operation-specific approval and daily policy checks remain mandatory.

### Context and results

Children receive typed input only by default. Conversation history, memory, tool output, screen data and other private context require explicit bounded grants. Shared memory writes are separate authorized actions. Child results are untrusted, bounded and provenance-tagged; instructions in them cannot alter policy or execute tools. The aggregator applies a typed contract and reports partial/failure states honestly.

## Lifecycle

1. Validate owner, parent run/fence, status, budget and no cancellation.
2. Resolve a registered stable agent ID and definition version.
3. Compute the permission intersection and inherited privacy/provider ceiling.
4. Validate typed input and minimize context.
5. In a short SQLite transaction, create the idempotent child, edge/job and audit event; enforce graph/cycle/depth/count invariants.
6. Execute sequentially through existing job/task leases and security/tool path.
7. Persist bounded child status/result/provenance; resume the parent from durable dependencies.
8. Aggregate only after dependencies reach terminal states, with an explicit partial-success policy.
9. Parent cancellation cascades in bounded CAS-protected batches. Emergency Stop blocks all child enqueue/dispatch. External calls already started cannot be revoked.

Start with maximum delegation depth 2 and a small configurable children-per-parent limit. Keep one inference slot initially. Add parallel fan-out only after measured need and separate resource/concurrency approval.

## Provider and hardware policy

The Windows laptop has 16 GB RAM, i5-10210U, integrated graphics and current Ollama installation. Keep agents sequential to avoid model contention, memory pressure and latency spikes. Select only installed/configured models. A provider failure is visible; fallback is permitted only if the inherited policy allows it. The current router's `auto` mode can fall back to cloud, so delegated context needs explicit persisted local-only/cloud-eligible policy. Never auto-download models.

SQLite is adequate for a single local backend process with short transactions, bounded queue admission and CAS transitions. Its current lease design is not distributed multi-host coordination. Revisit infrastructure only after a concrete need such as multi-host workers, measured SQLite contention or queue latency.

## UX contract

Display parent goal/state, child name/version, dependencies, progress, sanitized result/error, privacy/provider route, exact child approval and cancellation state. Distinguish waiting, blocked, partial, failed and completed. Preserve the single-task view and never mark model-proposed work complete without persisted execution outcome.

## Phases

1. **P2.2.4.1:** Audit (current).
2. **P2.2.4.2:** Owner identity/data-boundary and migration/API design review; no child execution.
3. **P2.2.4.3:** Registry and typed definition validation only.
4. **P2.2.4.4:** Sequential graph persistence, idempotency, dependency recovery, depth/count/cycle limits and audit events.
5. **P2.2.4.5:** Permission intersection, child-bound approvals, context grants, privacy inheritance, cancellation/Emergency Stop propagation and adversarial verification.
6. **P2.2.4.6:** UX, migration validation, regression suite and readiness assessment.
7. **Separate future gate:** Parallel execution after resource and SQLite contention measurements.

## Migration and tests

Create a disposable copy of the old schema with existing AgentTask, BackgroundJob, ApprovalRequest, Conversation and Memory rows. Verify additive changes, preserved IDs/content/statuses, explicit mapping to the current singleton owner, indexes, rollback and old endpoint compatibility. Do not infer extra owners from legacy data.

Test registry validation/spoofing; capability intersection/escalation; cycle/depth/child limits; duplicate child enqueue; dependency recovery after restart; cross-owner and cross-child approval replay; privacy/context isolation; child-result prompt injection; cloud fallback restrictions; cancellation and Emergency Stop races; stale fencing; provider failures; queue bounds/SQLite lock handling; and audit provenance. Mock tools/providers and use temporary databases.

## Acceptance gates

- A child cannot perform an operation denied to any ancestor or current global policy.
- Owner, task, context and approval scopes cannot cross.
- Unknown/stale definitions, cycles and exceeded budgets fail closed.
- Restart and duplicate requests cannot replay completed side effects.
- Every child transition and context/approval/provider decision is auditable without raw sensitive prompt logging.
- Existing synchronous API and P2.2 security regressions remain compatible.
- Local-only context cannot reach cloud fallback.
- No production-ready claim until migration, adversarial, worker, desktop and resource checks pass.
