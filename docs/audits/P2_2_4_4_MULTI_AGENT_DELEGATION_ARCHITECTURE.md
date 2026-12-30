# P2.2.4.4 — Multi-Agent Delegation Architecture

**Status:** Design proposal only. No delegation implementation is authorized.

## Design goals

Add bounded, auditable, sequential delegation while retaining ORBIT's single-owner, single-process SQLite deployment and existing security boundaries. Delegation must be durable across worker restarts, must not hold a parent lease while a child runs, and must not imply exactly-once execution. Parallel inference is out of scope.

## Proposed persistence model

Add an `AgentDelegation` table as the canonical edge between executions. A row should include:

| Field | Purpose |
|---|---|
| `id`, `owner_id` | Stable edge identity and explicit owner scope. |
| `parent_execution_id`, `parent_task_id`, `parent_step_id` | Server-derived parent provenance and the exact requesting step. |
| `child_task_id`, `child_job_id`, nullable `child_execution_id` | Persist child work and its eventual run. |
| `child_agent_id`, `definition_version`, `definition_fingerprint` | Pin the child to an immutable registered definition. |
| `request_key`, `request_hash` | Idempotent admission and detection of changed retries. |
| `depth`, `status`, timestamps/deadline | Bound recursion and support recovery/lifecycle reporting. |
| `effective_tool_categories`, `effective_tool_ids`, `privacy_ceiling` | Immutable effective ceilings for audit and dispatch checks. |
| `context_grant_id` or minimized grant snapshot | Explicit context provenance; absent means no inherited context. |

Use foreign keys with `RESTRICT` for execution/task/job provenance. Add indexes for owner, parent execution/status, child job, and child execution. Enforce a unique idempotency scope such as `(owner_id, parent_execution_id, parent_step_id, request_key)`. The same key and same canonical request hash returns the existing edge; the same key with changed content is rejected. Add uniqueness for the one canonical delegation per parent step if a step is not designed to request multiple children.

`AgentExecution.parent_execution_id` already exists but lacks a foreign key. Keep it as a compatibility/correlation field and validate it against the canonical edge. Do not rebuild the existing table solely to add this FK in an additive-only migration. All referenced rows remain retained; the known append-only ToolExecution relationship prevents deleting linked execution history.

## Identity and admission

Delegation is requested by a running background AgentTask step. The parent execution ID, owner, job generation, and task reservation are read from the server's persisted fenced execution context; none are accepted from an untrusted caller. A model-generated request is only a proposal. A `DelegationService` validates its schema, the parent's explicit delegation capability and allowed-child list, the child's enabled registry definition and exact version/fingerprint, depth and count budgets, privacy/context grants, current Emergency Stop, and policy budget.

The child task, child job, delegation edge, parent checkpoint/wait transition, and idempotency record are created in one short serialized SQLite write transaction. Recheck owner, current lease generation, parent cancellation, Emergency Stop, and capacity inside that transaction. Do no inference or external operation while holding it. A public API may display/request user intent in a later milestone, but it cannot submit a parent execution ID that establishes authority.

## Permission derivation

Effective child authority is a strict intersection:

`parent effective permissions ∩ child registered capability ceiling ∩ current global/tool policy`.

Intersect both tool categories and individual tool identifiers. Persist the resolved snapshot/hash, but re-evaluate current policy and the intersection at actual dispatch. Registry membership or a declared capability never authorizes an operation by itself: ToolRegistry and SecurityAuthority remain mandatory. Unknown, disabled, fingerprint-mismatched, or unavailable child definitions fail closed.

Approval does not inherit. A child's sensitive operation requires a fresh exact approval bound to owner, parent execution, delegation edge, child execution/task/step, registry identity, action, resource, and payload. A parent approval cannot be replayed for a child. DailyPolicyLimit remains the central owner quota; add a distinct `agent_delegate` budget and atomically consume it during child admission. Emergency Stop is checked during admission, claim/resume, and immediately before each consequential dispatch.

## Privacy and context

Privacy is monotonic: a child may narrow its parent's ceiling, never widen it. `local_only` is inherited as local-only. `cloud_allowed` permits a child to select local-only but does not override a narrower parent or private-conversation restriction. Provider routing enforces the persisted effective ceiling at dispatch; `auto` fallback cannot escape local-only. Missing, malformed, or unknown privacy metadata rejects execution.

Context defaults to `none`. The initial delegation milestone should pass only a bounded typed objective and necessary task metadata, not conversation history or memory. A future explicit grant must identify owner-scoped source records, specify permitted fields/use, enforce a size limit, redact secrets, and persist provenance. Private conversation and memory are never included absent explicit authorization and must remain local-only even then. Child results are untrusted data and cannot become executable instructions or permissions.

## Sequential lifecycle and worker protocol

1. **Parent running:** the worker owns a fenced job lease and AgentTask reservation. The orchestrator has a durable step checkpoint.
2. **Admission:** after current fence/cancellation/stop/policy checks, a short transaction records the edge, child task/job, parent checkpoint, and parent `waiting_children` state.
3. **Yield:** clear parent lease ownership and release the matching task reservation. Do not keep a worker thread, database transaction, lease, or model slot waiting for the child.
4. **Child queued/running:** the same sequential worker claims the child job. It revalidates ownership, registry fingerprint, permission/privacy ceilings, cancellation, Emergency Stop, and exact approval before dispatch.
5. **Child terminal:** child becomes `succeeded`, `failed`, or `cancelled`; persist its result as untrusted, safe metadata. A short fenced compare-and-swap updates the edge and either requeues the parent or applies the parent failure policy.
6. **Parent resume:** reacquire a new job generation and task reservation, load the same logical execution/checkpoint, and continue at the next step. Do not replay completed steps. A stable execution identity is required across resumes; whether this uses one AgentExecution row or explicit run segments is a schema decision to settle before implementation.
7. **Recovery:** startup and periodic reconciliation find child-terminal edges with parents still waiting and apply the same idempotent transition. Expired claims use existing lease-generation/expiry CAS. Recovery cannot override newer owners.

Add non-claimable durable `waiting_children` and `waiting_approval` job states, plus explicit task/execution statuses. Count waiting work toward tree and global limits. A parent may wait on one child at a time under this sequential design. Default child failure behavior should be fail-fast for the parent while preserving completed sibling results and marking partial completion explicitly if any child already completed.

Current `AgentOrchestrator.execute()` writes step results at completion and cannot resume from a durable checkpoint. It must gain an explicit checkpoint/resume contract before delegation is enabled. Current worker handling also treats a non-completed task result as failure. These are prerequisites, not optional refinements.

## Cancellation, stop, retries, and timeouts

Parent cancellation atomically marks the parent request and traverses descendants in bounded owner-scoped batches. Queued/retry/waiting children become cancelled by CAS; running children receive cooperative cancellation and check it before every next tool dispatch. Child cancellation does not implicitly cancel the parent unless the defined fail-fast policy applies. Emergency Stop blocks all new admissions and dispatches and cancels queued/waiting work; running cooperative handlers observe it at checks. A check-to-call race and an already accepted OS/provider operation cannot generally be rolled back.

Retry only operations proven safe. Pre-dispatch failures may retry with bounded exponential backoff. A child with a consequential operation whose completion is uncertain must not be automatically retried without a tool-level idempotency mechanism or an explicit safe policy. Preserve existing conservative AgentTask retry semantics. Persist a logical deadline so parent resume does not reset the total timeout. Timeouts are cooperative; they cannot forcibly stop arbitrary synchronous Python or an OS action already in progress.

## Audit lineage

Persist and validate the chain:

`root AgentExecution → parent AgentExecution → child AgentExecution → ToolExecution`.

The canonical `AgentDelegation` edge provides task/job/owner/request provenance; `AgentExecution.parent_execution_id` identifies the parent run; each ToolExecution directly references the originating execution. Validate all links in one owner scope and against the execution's pinned definition fingerprint. Keep append-only audit records and existing triggers. Do not delete or prune execution history. A failed or denied dispatch keeps its execution linkage where an execution exists.

## Additive migration and transaction boundaries

Add the delegation table, indexes, and only necessary nullable fields/status values. Existing tasks and executions remain intact and are not assigned fabricated parentage. Existing rows with no delegation metadata remain roots. No historical parent links are inferred. Use additive `init_db` migration behavior and test fresh and representative pre-change databases in disposable files. Prefer explicit check constraints where supported without rebuilding; otherwise enforce transitions in compare-and-swap service methods and test them.

Child admission is one `BEGIN IMMEDIATE` transaction covering request-key uniqueness, parent/child owner validation, delegation budgets, tree limits, child task/job, edge, and parent wait/checkpoint. Claim, heartbeat, completion, cancellation, and recovery remain short CAS transactions. Inference and tool execution occur outside write transactions. A duplicate admission must return or reject deterministically without leaving partial records.

## Proposed conservative limits for validation

Initial design defaults: depth 2 edges below root; at most 3 direct children per parent execution; at most 8 descendants per root; one active inference/worker execution; at most 12 active jobs per tree; 10 delegations per owner per day through `DailyPolicyLimit`; 4,000 Unicode characters for objective plus explicitly granted context; child deadline 300 seconds within the existing 900-second job ceiling. These are proposed defaults requiring product/policy review, not measured performance guarantees. Queue capacity remains an independent global ceiling.

## Implementation sequence (future authorization required)

1. **4.5-A — persistence/contracts:** additive edge schema, constraints/indexes, migration tests, immutable request and run-policy snapshots; delegation disabled.
2. **4.5-B — admission boundary:** typed internal request, explicit root opt-in and child allowlist, permission/privacy intersections, idempotency, limits, atomic child creation; no execution yet.
3. **4.5-C — sequential checkpoint/yield/resume:** waiting states, resumable orchestrator, lease/reservation release and reacquisition, child completion and restart reconciliation.
4. **4.5-D — approvals/cancellation/stop:** durable exact child approvals, tree cancellation, Emergency Stop propagation and race tests.
5. **4.5-E — context and result contracts:** bounded explicit grants; typed untrusted results; memory/private-context tests.
6. **4.5-F — adversarial review and UI contract:** migration, concurrency, lineage, failure, privacy, UX and operational review. No parallel inference.

Each milestone requires separate authorization, focused and full regression tests, documentation, and independent review where requested.
