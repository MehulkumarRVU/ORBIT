# P2.2.4.4 — Multi-Agent Delegation Security Review

**Review type:** Architecture threat review, read-only. **Decision:** delegation must remain disabled until the controls and prerequisites below are implemented and independently verified.

## Security invariants

1. The authenticated owner is derived by the backend. All parent, child task, execution, job, approval, context, and audit references must match that owner.
2. The current fenced parent execution, not a client or model field, is the authority for a delegation request.
3. Child effective tool authority is the intersection of parent effective authority, the exact enabled child definition's ceiling, and current global/tool policy. Unknown or unresolved inputs deny.
4. Registry identity is immutable by `(agent_id, version, fingerprint)`. Definition mismatch or disabled state denies execution; an agent registry entry does not itself authorize a tool.
5. Approval is not inherited. Sensitive child operations require fresh approval bound to exact owner, parent execution, delegation edge, child execution/task/step, agent definition, action, resource, and payload.
6. A child's privacy ceiling cannot exceed its parent. Provider routing enforces the persisted ceiling at inference dispatch; local-only must not fall back to cloud.
7. Context access defaults to none. Private conversation and memory are not implicitly shared; an explicit grant is owner-scoped, bounded, minimized, and auditable.
8. Emergency Stop, cancellation, SecurityAuthority, ToolRegistry, DailyPolicyLimit, job lease fencing, task reservation, and append-only audit checks remain active at their existing boundaries and are rechecked at dispatch.
9. Stale workers cannot dispatch another operation or write over newer generations. An external effect already accepted may remain in flight and cannot be represented as rolled back.
10. Execution/tool audit history is retained. The existing append-only relationship means linked execution deletion fails; do not weaken it or add pruning.

## Threat analysis

| Threat / scenario | Required defense | Residual concern |
|---|---|---|
| Child agent impersonation | Resolve ID/version/fingerprint from controlled registry; do not trust display name or model output; reject disabled/missing/mismatched definitions. Persist exact identity on edge/task/execution. | Registry migration or version ledger defects could misbind historical plans; retain fail-closed behavior where fingerprint is absent. |
| Parent execution ID spoofing | Do not accept parent ID as authority from public payload. Derive from current server-side fenced execution and verify task/job/owner linkage in the admission transaction. | Internal code paths must not expose a caller-controlled override. |
| Permission escalation | Intersect persisted parent effective categories and individual tool IDs with registered child ceiling and current policy. Recheck at ToolRegistry dispatch; SecurityAuthority remains final. | Any handler bypassing ToolRegistry would violate the boundary; audit all dispatch paths before implementation. |
| Approval replay or widening | No inherited approval. Bind exact approval to owner, edge, parent and child executions, task/step, agent definition, exact action/resource/payload; single use and current stop/policy checks. | Existing approvals are not delegation-bound. Legacy records must not authorize child operations. Durable waiting/resume is missing today. |
| Privacy escalation/cloud fallback | Monotonic privacy intersection, explicit context grant only, local-only provider boundary, private data forces local-only, missing/unknown metadata denies. | Provider adapters added later must receive and enforce the same ceiling; planner-only checks are insufficient. |
| Cross-owner references | Owner columns and owner-scoped queries on edge and all related records; verify every FK target owner within serialized admission. | SQLite does not provide a simple composite owner FK unless schema uses composite keys; application transaction validation must be tested against races. |
| Circular delegation / recursion | Persist depth and ancestry; reject ancestor/self target and cap depth. Validate atomically before child creation. Fixed registry allowlist also constrains graph. | Corrupt legacy/migrated lineage must cause denial, not depth reset. |
| Excessive recursion, fan-out, or queue abuse | Bound depth, children, descendants, active tree jobs, context bytes/chars, wall-clock and daily owner delegation budget; count waiting work. Serialize admissions with `BEGIN IMMEDIATE`. | Defaults need product review and should be configurable only through validated policy, not arbitrary request values. |
| Duplicate child execution | Stable request key plus canonical request hash, unique constraint, one atomic admission transaction; recover and return the original child on identical retry. | A tool side effect can still be uncertain after dispatch. Idempotent admission is not exactly-once execution. |
| Stale worker dispatch | Verify job generation/lease, task reservation, cancellation, stop, approval, and child effective policy immediately before each consequential dispatch. Propagate lease-loss cancellation. | A narrow check-to-call race remains; external systems may accept an action after the last check. |
| Parent cancellation races | Persist cancellation first; CAS queued/waiting child cancellation; cooperative running cancellation; check before each subsequent dispatch and on resume. Fence completion so cancellation cannot be overwritten by success. | Already-started OS/provider operations may finish. Parent and child terminal-state ordering needs explicit CAS rules. |
| Emergency Stop races | Deny admission while stopped; check at child claim/resume and dispatch; cancel queued/waiting descendants in bounded batches; do not auto-resume while latched. | Stop can race immediately after a check and before an external call. No claim of rollback for an accepted operation. |
| Audit provenance tampering | Server-generated IDs, immutable definition fingerprints, FK/owner validation, append-only events, ToolExecution→AgentExecution linkage, canonical Delegation edge; no API-supplied audit identity. | Denormalized `AgentExecution.parent_execution_id` currently has no FK; canonical edge must cross-validate it. Keep all linked execution rows. |
| Prompt injection via child result | Treat result as typed, bounded untrusted data; never reinterpret as authority or raw tool plan. Parent planner receives it as data with provenance. | Content can still influence parent reasoning; tool authorization and privacy checks must remain independent of text. |
| Parent/child partial failure | Persist each child outcome and checkpoint. Fail fast by default; never replay completed side effects solely because a parent resumed. Record partial completion explicitly. | Orchestrator currently lacks durable step checkpoints and safe resume; enabling before this is high risk. |

## Permission and policy algorithm

At admission, compute and persist a canonical effective ceiling:

`effective_child = parent_effective ∩ child_definition_ceiling ∩ current_global_policy`.

The intersection includes allowed tool categories, individual tool IDs/actions, provider privacy, and bounded resource policy. At dispatch, revalidate:

- parent/child/edge owner and immutable identity;
- current job lease generation and task reservation;
- effective tool ID/category against both persisted child snapshot and current parent/global policy;
- current agent enabled state and exact definition fingerprint;
- cancellation and Emergency Stop;
- fresh exact approval and daily policy limits when required.

If the current registry/policy has narrowed since admission, current restrictive policy wins. If required identity or snapshot data is absent or malformed, deny rather than reconstructing broader authority.

Daily delegation admission uses a distinct `agent_delegate` policy budget, while consequential child tools continue through their normal DailyPolicyLimit path. These budgets are not substitutes for one another. Missing or disabled delegation budget denies admission.

## Privacy rules

- `local_only` is absorbing down the tree.
- `cloud_allowed` may be narrowed by a child; it cannot override parent/private restrictions.
- `auto` routing is subordinate to the persisted ceiling. Local-only means no cloud fallback on local model failure.
- No conversation or memory context is shared by default.
- Explicit grants identify specific owner-owned data and approved fields, are size-bounded and immutable for the child run. Do not pass credentials, raw approval material, or unrestricted memory search.
- Private conversations remain excluded and local-only. Granting a summary must not convert private source material to cloud-eligible content.
- Provider errors must not silently route data to a less restrictive provider.

## Lifecycle race controls

| Race | Required serialization/CAS outcome |
|---|---|
| Duplicate admission vs capacity | Unique request key and tree budget in one `BEGIN IMMEDIATE`; return existing equivalent request or reject changed hash; no partial task/job rows. |
| Admission vs parent cancellation/Emergency Stop | Recheck both inside the same write transaction before creating child and moving parent to wait. Deny if either is active. |
| Child terminal vs parent cancellation | Parent cancellation wins if committed first; child completion update is generation/status CAS and cannot transition cancelled parent/job to succeeded. |
| Lease expiry vs dispatch | Fence check directly at dispatch boundary; lost or uncertain ownership aborts new operations. It cannot undo an already-started operation. |
| Recovery vs heartbeat/claim | Compare generation and observed lease expiry; update only the exact expired owner. A renewed/new generation is untouched. |
| Worker restart with terminal child | Idempotent reconciliation CAS requeues/resumes the parent once; child task/step checkpoint prevents repeat dispatch. |
| Stop vs running operation | Stop latch blocks the next operation and all resume/admission; record accepted operation outcome as uncertain where it cannot be observed. |

## SQLite and audit requirements

Use additive migration only: add a delegation edge table, indexes, and narrowly required nullable metadata/status support. Do not infer ancestry for existing rows. Child admission must atomically verify owners, parent fence, registry pin, depth/limits, budgets, idempotency, and capacity while creating child task/job/edge and parent checkpoint/wait state. Keep database transactions short; no model inference or tool call inside one.

Use `RESTRICT` foreign keys for canonical lineage. Add indexes for owner/status, parent execution/status, child job, and child execution. SQLite foreign-key activation and migration behavior must be exercised in disposable fresh and pre-existing databases. Existing append-only ToolExecution and BackgroundJobEvent records remain immutable. Do not delete execution history; no cascade delete is permitted for lineage-bearing rows.

## Security blockers before delegation can be enabled

1. No durable AgentOrchestrator step checkpoint or resumable execution contract exists.
2. No `waiting_children` or `waiting_approval` durable job lifecycle exists.
3. Existing job handler does not support parent yield/resume and currently treats non-completion as failure.
4. Existing approval flow is not a durable child approval wait/wake mechanism and does not bind a delegation edge/run identity.
5. No persisted parent effective-permission snapshot or explicit child allowlist/capability exists today.
6. Parent-tree cancellation, Emergency Stop reconciliation, tree budgets, and result provenance are absent.

These are architecture dependencies, not permissions to weaken existing checks. Keep delegation disabled until each is implemented and tested.

## Proposed resource limits

Provisional conservative defaults for validation: depth 2 below root; 3 direct children per parent; 8 descendants per root; one running execution; 12 active jobs per tree; 10 delegations per owner/day; 4,000 Unicode characters total for objective and explicitly granted context; 300-second child deadline within the existing 900-second job ceiling. Count waiting jobs as active. These values are design proposals, not performance measurements, and should be reviewed before policy configuration.

## Residual risks and approval gate

No architecture can guarantee rollback of arbitrary external operations. A tool may have accepted an action just before a cancellation, Emergency Stop, or lease-loss observation; record this honestly and block subsequent dispatch. SQLite is appropriate only for the documented single-process deployment; multi-process/multi-host workers require a new concurrency design and review. Sequential delegation reduces resource pressure but increases latency and makes durable checkpoint semantics essential.

**Recommendation:** approve the design for staged implementation only after resolving the listed decisions. Do not enable delegation as part of a documentation audit. Each implementation milestone needs separate authorization and independent verification. P2.2.4.5 is not started.
