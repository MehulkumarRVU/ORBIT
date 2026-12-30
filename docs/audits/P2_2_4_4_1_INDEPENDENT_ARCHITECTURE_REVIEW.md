# P2.2.4.4.1 — Independent Multi-Agent Architecture Review

**Review type:** Read-only architecture review. No delegation implementation authorized.

## Final verdict: CONDITIONAL APPROVAL

The proposed direction—bounded sequential delegation on the existing single-process SQLite worker, with strict permission/privacy intersection and append-only lineage—is compatible with ORBIT's current deployment constraints. The design is **not ready for implementation** until the high-severity lifecycle conditions below are resolved in a revised design. Conditional approval applies only to the architectural direction, not to source/schema implementation or activation of delegation.

## Method and scope

Reviewed the P2.2.4.4 audit, architecture and security review; current `AgentOrchestrator`, agent registry and task reservation; `AgentExecution`, `AgentTask`, `BackgroundJob`, approval and ToolExecution models; JobService and JobWorker; ToolRegistry, SecurityAuthority/approval paths, provider router and API; and prior P2.2.4.1 architecture/security reports and P2.2.2.4/P2.2.3.3 reliability verification. This was a static architecture review; no application tests or database experiments were needed to evaluate the proposed lifecycle. The current worktree already contains uncommitted P2.2.4.3.1 changes. They were preserved; no application files were modified and nothing was staged, committed or pushed.

## Existing implementation compatibility

- `AgentOrchestrator.execute()` creates an `AgentExecution` for a run, processes task steps sequentially, and persists final step/task results. There is no durable per-step checkpoint or resume API. The current execution records use `parent_execution_id`, but no parent/child execution lifecycle exists.
- `JobWorker` atomically claims and fences one job at a time. `_execute_agent_task` is a fixed handler and expects normal completion; current job states do not include `waiting_children` or `waiting_approval`.
- `AgentTaskReservation` prevents overlapping synchronous/background runs and releases by owner/token/generation. A parent that yields must give up both its job ownership and task reservation before a child is eligible to run.
- Tool dispatch passes through `ToolRegistry` and `SecurityAuthority`; the current provider router enforces persisted `local_only` at provider dispatch. Existing approvals bind owner/task/step/operation but not a delegation edge or parent/child execution.
- `ToolExecution.agent_execution_id` is nullable and append-only trigger behavior makes deletion of linked execution history fail. The proposal correctly retains execution rows and proposes a canonical delegation edge without rebuilding the existing `AgentExecution.parent_execution_id` column.
- The prior P2.2.2/P2.2.3 reviews support SQLite only for the documented single-process worker model. They also document that a fence cannot undo a synchronous external operation already accepted and that task reservation/job lease renewal are separate row updates with a conservative transient split window.

## Findings by severity

### High

**H-01 — Stable execution identity and checkpoint ownership across resume are unresolved.**

The architecture explicitly leaves open whether a resumed parent uses one `AgentExecution` row or run-segment rows. This is not merely a storage preference: ToolExecution links to one execution; approvals must bind the child run; `AgentTask.last_execution_id` identifies the current execution; and delegation idempotency is keyed to parent execution and step. Creating a new execution on every resume can make the same logical parent step appear new and allow duplicate child admission or obscure lineage. Reusing one execution row needs an explicit status/checkpoint transition and a rule preventing another run from mutating that identity.

**Required before implementation:** define one stable logical execution ID for the entire parent lifecycle, or define immutable run-segment IDs plus a stable logical execution ID. Specify the authoritative checkpoint schema, step cursor, completed-step result/provenance, and transaction that binds checkpoint revision to the fenced generation. Replaying a completed step must be impossible by CAS, not only by orchestrator convention.

**H-02 — Parent job lease, task reservation and child eligibility need one atomic yield boundary.**

The design says child admission, parent checkpoint and parent `waiting_children` transition occur transactionally, then describes lease/reservation release in a yield step. Unless these operations are part of the same SQLite transaction, the old worker can remain authorized or the parent can lose its reservation while its job still appears running. The existing code protects these resources independently; P2.2.3.3 explicitly found the two lease renewals are not atomic. A parent/child boundary must not create an interval where the child is claimable while the parent handler can dispatch, or where a parent waiting row retains a live claim.

**Required before implementation:** define a single transaction/CAS that (a) validates exact job token/generation/expiry and task reservation token/generation, (b) records the checkpoint and delegation edge, (c) transitions parent job/task/execution to their wait state, and (d) clears the matching parent lease and task reservation. If any part cannot be made atomic, define a safe intermediate non-dispatchable state and recovery protocol. Child job eligibility must be gated on that completed yield transaction.

**H-03 — Parent/child terminal transition table and race winner are underspecified.**

The documents state that a child terminal event requeues or terminalizes the parent through CAS and that cancellation wins if committed first, but do not enumerate legal edge/job/task/execution transitions or define how parent resume competes with cancellation, stop, lease recovery, approval waiting, and a second reconciliation worker invocation. There is also no precise outcome for cancellation after child success but before parent requeue, or for a parent whose total deadline expires while its child is active. Without one authoritative transition table, an edge can be terminal while its parent remains waiting indefinitely, or stale completion may requeue a cancelled parent.

**Required before implementation:** publish a state-transition matrix for parent job, child job, edge, task and execution, including CAS predicates and terminal-state precedence. Define the recovery query for every nonterminal edge and prove each child-terminal/parent-waiting combination is either resumed or terminalized idempotently. Define deadline expiry and fail-fast/partial-result semantics.

### Medium

**M-01 — Idempotency key scope conflicts with multi-child fan-out at one step.**

The proposal suggests uniqueness on `(owner, parent execution, parent step, request_key)` and also suggests a unique delegation per `(parent execution, parent step)`, while proposing up to three direct children per parent. Those rules permit multiple children only if a single step's complete child set is treated as one batch request. The contract does not define whether one step may issue a batch, multiple independently keyed requests, or one child only.

**Required:** choose a canonical request shape. Prefer one immutable delegation-batch request per parent step with an ordered bounded child list, request hash and stable child ordinal; or explicitly permit independent child keys and remove the one-edge-per-step uniqueness. Test retry with same hash, changed hash, partial batch persistence and concurrent duplicate calls.

**M-02 — Nested limit accounting needs an explicit root identity and active-state definition.**

Depth/descendant/active-job limits are proposed and the documents say to count waiting work, but the data model does not identify a stable root execution across parent resume segments. “Active executions” is also ambiguous: one sequential worker can have a parent waiting and a child running simultaneously, while only one inference is active. A budget keyed only to the currently resumed `AgentExecution` could be reset or bypassed by nesting/resume.

**Required:** persist a server-derived immutable `root_execution_id`/tree ID and calculate depth, total descendants, active jobs and timeout against it in the serialized admission transaction. Define active as queued + retry-wait + running + waiting-child + waiting-approval where applicable. Keep the single inference-slot constraint separate from total active tree jobs.

**M-03 — Daily delegation budget idempotency/atomicity is not fully specified.**

The design requires `agent_delegate` consumption in the child-creation transaction. Existing DailyPolicyLimit has an atomic usage operation, but a duplicate retry must not consume again and failure/rollback behavior needs explicit coupling to the edge idempotency row.

**Required:** consume budget only for a new edge after duplicate resolution, in the same transaction as edge/task/job admission; rollback the quota increment if admission fails. Specify how daily reset interacts with a delayed retry of an already-admitted request.

**M-04 — Child approval waiting is appropriately identified as a blocker, but is sequenced too late for child execution.**

The sequence places durable approval and stop/cancellation propagation in 4.5-D after 4.5-C sequential child execution. However, a child may contain a sensitive tool step from its first execution. Current orchestrator can return `awaiting_approval`, but the worker treats non-completion as failure and there is no durable approval wake/resume. The architecture correctly says the feature is missing, but implementation must not run a child capable of sensitive work before the exact approval-wait lifecycle exists.

**Required:** either implement/verify durable child approval before enabling any child execution, or restrict initial child definitions to tools that cannot require approval and enforce that restriction at registry validation and dispatch. No temporary bypass is acceptable.

**M-05 — Context-grant revocation and snapshot semantics need definition.**

The proposal describes immutable explicit grants but not whether a grant is frozen at admission or revalidated/revoked at each inference. A snapshot can preserve authorization after the source becomes private/revoked; live revalidation can change a running task's input across resume.

**Required:** define a minimal immutable projection snapshot with grant provenance, consent version and source privacy classification, or define revocation semantics that cancel future dispatch. Preserve local-only for private sources even when granted.

### Low

**L-01 — Suggested defaults are plausible design bounds but unmeasured.**

Depth 2, three children, eight descendants, twelve active jobs, ten delegations/day, 4,000 characters, and 300 seconds are explicitly provisional. Keep them policy-controlled and validated; do not present them as hardware-tested capacities.

**L-02 — UI/audit visibility is not yet tied to a defined event contract.**

The architecture calls for child progress, sanitized outcomes, provider route and approval state, but does not specify which append-only event is emitted for edge admission, yield, resume, cancellation propagation, stop denial, or recovery repair. Define event names and redaction before enabling the UX.

## Required security conditions

The permission and privacy model is directionally sound and should remain mandatory:

- Server-derived parent identity; no caller-supplied parent/owner/execution IDs establishing authority.
- Exact enabled child ID/version/fingerprint resolution; no unknown, disabled or changed definition execution.
- Effective tool authority intersection of parent effective categories/individual tool IDs, child definition ceiling, and current global policy, checked again at ToolRegistry dispatch. Registry declarations are ceilings, not grants.
- Fresh child-specific approvals bound to owner, delegation edge, parent and child logical execution, task/step, definition fingerprint and exact action/resource/payload. No parent or sibling approval reuse.
- Monotonic privacy inheritance at actual provider dispatch. `local_only` is absorbing and no fallback to cloud is allowed; private source context remains local-only.
- Context default none, explicit owner-scoped minimization, child output treated as untrusted data.
- Emergency Stop, cancellation, lease fence, task reservation and daily policy checks at admission, resume and each consequential dispatch.
- Append-only ToolExecution/BackgroundJobEvent and retained AgentExecution history. No deletion/pruning to work around the known FK/trigger interaction.

The design must additionally specify database-level ownership strategy. Separate owner fields plus application checks do not provide relational owner equality. For every edge, validate each referenced row's owner inside the serialized transaction; consider composite `(owner_id, id)` unique keys/FKs only if they can be added without unsafe table rebuilds. Cross-owner references must fail closed.

## Lifecycle completeness assessment

The proposal includes the principal phases: child admission, queued/running child, terminal child, parent wait/resume, cancellation and recovery. It does **not yet fully specify** the state machine needed to guarantee no parent remains waiting:

| Event | Required deterministic result |
|---|---|
| Child admitted | Edge, child task/job, parent checkpoint/wait, and release of parent claim/reservation commit as one safe yield. |
| Child succeeds | One CAS records terminal result and advances/requeues parent; repeat reconciliation is a no-op. |
| Child fails/cancels | Explicit fail-fast or partial policy terminalizes/requeues parent exactly once; completed child side effects are not replayed. |
| Parent cancellation wins first | Parent terminal cancellation and bounded child cascade; subsequent child completion cannot requeue parent. |
| Child completion wins first | Parent may become resumable; cancellation can still win before a new dispatch and must prevent tool execution. |
| Emergency Stop | No admission/resume/new dispatch; waiting children remain blocked/cancelled according to the explicit policy and cannot auto-resume while latched. |
| Parent deadline expires | Parent and descendants move to bounded terminal/cancel-request states; no lease reset on resume. |
| Worker crash/restart | Reconciliation handles every terminal-child/waiting-parent and expired-running combination using generation/expiry CAS and stable checkpoint identity. |

## Worker, SQLite and resource review

The current sequential worker can execute a child without parallel inference if the parent truly yields. Short `BEGIN IMMEDIATE` transactions and bounded recovery batches fit the documented local deployment. This is not evidence for multi-process worker support. Preserve generation/expiry CAS and use a canonical edge uniqueness constraint; do not rely on process-local locks for correctness.

The design's limit values can be sound only if every nested admission charges the immutable root tree, includes all waiting states, and performs budget/count/idempotency/capacity checks under the same serialized transaction. A child must not reset root deadline, fan-out, depth, daily budget, or context allowance. Keep global queue capacity in addition to per-tree limits.

## Audit and traceability review

The proposed chain `root AgentExecution → parent AgentExecution → child AgentExecution → ToolExecution` is directionally complete if (1) logical execution identity remains stable across resume, (2) each child execution's `parent_execution_id` matches its immutable `AgentDelegation` edge, (3) all IDs and owners are resolved server-side, and (4) failed/denied attempts with an execution retain the linkage. The edge should itself have append-only lifecycle events. Since existing `AgentExecution.parent_execution_id` lacks an FK, validate it against the canonical edge and keep rows retained. Do not use `ON DELETE SET NULL` as a way to erase provenance; the current append-only trigger makes linked deletion fail and remains a known limitation.

## Recommended implementation sequence

No implementation should start until H-01 through H-03 are resolved in the design. Afterward, use small independently testable milestones with independent review between them:

1. **Design closure (prerequisite, before code):** settle stable logical execution/run-segment identity, transition matrix/CAS ownership, and one-step idempotency shape. Add migration diagram and crash/race table to architecture docs.
2. **Persistence only, delegation disabled:** additive edge/root/checkpoint records and indexes; disposable fresh/upgrade migration tests; owner/reference constraints; append-only events. Independent schema review.
3. **Admission service only, no child dispatch:** exact registry/allowlist resolution, permissions/privacy snapshots, idempotency, root-scoped limits and budget transaction. Concurrency, duplicate and rollback tests. Independent security review.
4. **Approval-safe single child execution:** either durable approval waiting first, or prove child definitions cannot contain approval-required operations; one sequential child, no recursive delegation initially. Exercise actual JobWorker/ToolRegistry/SecurityAuthority paths.
5. **Parent yield/resume and recovery:** stable checkpoint, atomic lease/reservation release, child terminal CAS, restart reconciliation, parent/child cancellation and stop race tests. This is a high-risk milestone and needs dedicated adversarial review.
6. **Bounded nested delegation and explicit context grants:** enable depth/fan-out only after one-child lifecycle passes; add root budget, privacy revocation semantics, prompt-injection and cross-owner tests.
7. **UI and readiness:** activity tree, approvals, cancellation/progress, operational diagnostics; full backend/desktop, migration, reliability, and security verification. No parallel inference without a separate measured case and approval.

## Risks and residual limitations

- A final fence/stop/cancellation check races with the external call boundary. Already-started OS/provider actions may complete; no rollback or exactly-once claim is valid.
- A checkpoint written after a side effect cannot by itself establish whether the side effect completed before crash. Use safe tool idempotency or fail closed with uncertain outcome.
- SQLite and the current worker are appropriate only for one local backend process; external database writers and multiple processes are outside the verified model.
- Execution history is retained indefinitely under current append-only linkage. Storage growth remains an operational constraint; pruning is not approved.
- Proposed resource limits have not been measured on target hardware.

## Review outcome

**Conditional approval of the sequential, owner-scoped SQLite architecture direction.** H-01, H-02 and H-03 block implementation. M-01 through M-05 should be resolved in the design or assigned as explicit gates before their affected functionality. Do not start delegation code or P2.2.4.5 until a revised design addresses the high findings and receives explicit user approval.
