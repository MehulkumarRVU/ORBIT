# P2.2.4.4.2 — Delegation Architecture Blocker Resolution

**Status:** Design correction only. Delegation remains unimplemented. No source, schema, migration, test, or dependency changes are authorized by this document.

## Decision

This document resolves the three high findings and the five medium design questions from `P2_2_4_4_1_INDEPENDENT_ARCHITECTURE_REVIEW.md`. The correction is implementable on the existing SQLite database and single sequential worker, but it requires a transactional parent/child protocol and resumable orchestrator that do not exist today. Existing sync/background behavior must not be treated as if it already has this protocol.

The central rules are:

1. One `AgentExecution.id` is the stable **logical execution identity** for the entire task, including every worker restart and lease generation.
2. A parent yield and child admission are one SQLite `BEGIN IMMEDIATE` transaction. Parent lease and task reservation are checked and cleared in that same transaction.
3. A checkpoint revision is append-only and is the sole resume cursor. Side effects left in an unresolved `dispatching` checkpoint are never automatically replayed.
4. Every competing transition is a conditional update against current state, owner, task/run identity, expected checkpoint revision, lease token/generation/expiry, cancellation flag, and relevant delegation edge. The winner commits; a loser reloads and returns conflict/no-op without dispatch.
5. Child execution remains sequential. No Redis, Celery, distributed locks, or parallel inference.

## HIGH-1 — Stable execution identity and checkpoints

### Identity definitions

| Identity | Meaning | Lifetime |
|---|---|---|
| `AgentExecution.id` | Stable logical execution of one AgentTask. It owns the execution lineage and checkpoint stream. | Created once; unchanged across resume, retryable pre-dispatch recovery, worker restart, and lease generation changes. |
| `AgentExecutionAttempt.id` | One worker claim/handler attempt for a logical execution. | New for every claim that begins execution work; append-only outcome record. |
| `BackgroundJob.id` | Durable scheduled work item for that logical task. | Stable across claims and parent wait/resume. Parent resume reuses the same job. |
| `BackgroundJob.ownership_generation` | Monotonic fencing generation for one job claim. | Incremented on every successful claim; never used as logical execution identity. |
| `worker_token` | Random owner token for the current claim. | Replaced on each claim; cleared on yield, release, recovery, or terminalization. |
| `AgentTaskReservation.execution_generation` | Monotonic task-reservation fence. | Incremented on reservation; must match the current job claim while running. |
| `checkpoint_version` | Monotonic committed cursor/state revision for one logical execution. | Incremented by each committed checkpoint/state change; never reused. |

Creating another worker attempt or lease generation **must not** create another AgentExecution. A child has its own stable AgentExecution, created with its child task/job and edge during admission so child approvals can bind its exact identity before dispatch. `AgentExecution.parent_execution_id` points to the stable parent logical execution. A canonical delegation edge is still the source of parent-step and checkpoint provenance.

Root execution uses `root_execution_id = id`. Each descendant persists the same root ID. Existing `AgentExecution.parent_execution_id` remains nullable and has no FK; the edge table is canonical and all owner/parent/child values must be cross-validated. Never fabricate a parent for legacy records.

### Proposed persistence

Add these records/fields additively:

**`AgentExecution` additions:** `root_execution_id`, `checkpoint_version`, `current_checkpoint_id`, `resume_count`, `deadline_at`, `waiting_delegation_id`, and a typed status. For a root, root ID equals its own ID. Child execution records persist parent ID, root ID, edge ID, and the parent's checkpoint version that admitted them.

**`AgentExecutionCheckpoint` append-only rows:** `(id, owner_id, execution_id, version, phase, next_step_id, completed_step_ids, task_revision/hash, delegation_request_id, delegation_id, result_digest, created_at)`. A unique `(execution_id, version)` constraint forbids revision replacement. Checkpoints contain bounded control/provenance data, not unrestricted prompts or credentials. Existing sanitized task step/result persistence remains the data source for approved outputs; checkpoint stores its revision/hash and cursor. If a result cannot be safely persisted/redacted, store only a digest and fail closed on resume rather than reconstructing it from logs.

Checkpoint phases:

- `ready`: next step has not begun.
- `dispatching`: the intent and exact step identity were committed before calling a tool/provider.
- `step_completed`: the step's persisted result is committed and cursor advanced.
- `waiting_child`: a delegation edge and child are committed for this checkpoint.
- `waiting_approval`: exact required approval IDs/step binding are persisted; no sensitive dispatch has occurred.
- `terminal`: execution ended with a final result/status.

**`AgentExecutionAttempt` append-only rows:** attempt ID, owner, execution ID, job ID, job generation, task-reservation generation, worker identity, start/end, safe outcome class, and checkpoint revision observed. Never store token secrets. Attempts explain which worker claim wrote a checkpoint; they do not supersede the logical execution ID.

**`AgentDelegationRequest` batch row:** owner, stable request ID, parent execution/task/step, parent checkpoint version, caller-independent idempotency key, canonical request hash, child count, state, creation time. Unique scope is `(owner_id, parent_execution_id, parent_checkpoint_version, parent_step_id, request_key)` and at most one batch is allowed for a given `(parent_execution_id, parent_checkpoint_version, parent_step_id)`. A batch has 1–3 ordered children. A retry with the same key/hash returns the same request and child IDs without charging budget again; changed hash under the key, or a second batch for that exact step/checkpoint, is rejected. This gives deterministic multi-child admission without ambiguous “one edge versus three children” uniqueness.

**`AgentDelegation` child rows:** request ID, child ordinal, owner/root/parent execution, parent task/step/checkpoint version, child task/job/execution, exact child ID/version/fingerprint, depth, effective permission/privacy snapshot hashes, explicit context grant/version if any, status and timestamps. Unique `(request_id, child_ordinal)` and unique child task/job/execution references prevent duplicate child association. All lineage FKs use `RESTRICT`; nullable forward references are allowed only until the same admission transaction creates all child records.

**Task/job additions:** parent/child job state and wait references, `recovery_required`, immutable root/deadline/checkpoint references, plus the exact fields needed to join job claim and task reservation. New states are strings enforced by the transition service/CAS and regression tests; no table rebuild is needed just to add values.

### Checkpoint and resume protocol

1. On first background claim, one serialized transaction verifies owner/task and no prior logical run, creates the single AgentExecution and initial `ready` checkpoint, links `AgentTask.last_execution_id`, creates the attempt row, and binds the claim/reservation. It commits before inference or tool dispatch.
2. Before each tool dispatch, commit a new `dispatching` checkpoint for the exact step and expected task revision while checking current job and task ownership. Call ToolRegistry only after this commit and the normal SecurityAuthority/approval/privacy checks. No other worker can claim the running job.
3. If the tool returns and its sanitized result is persisted, commit `step_completed` with the next step cursor and incremented version under the same current fence. The AgentExecution ID does not change.
4. For a delegation, commit `waiting_child` and the child batch/edges atomically (protocol below). The checkpoint records the exact parent step, version, child request and delegation IDs.
5. When a child completes, its result is written to the edge under bounded/sanitized result rules. Parent resume writes a new checkpoint revision that references the exact child edge/result digest and advances to the next parent step. The parent is claimable only after that transaction commits.
6. A resumed claim loads `AgentExecution.current_checkpoint_id`, verifies its version/hash, root deadline, task snapshot revision and terminal child/approval evidence, and starts at `next_step_id`. It never creates a fresh AgentExecution for resume.
7. A job claim CAS increments `ownership_generation`. The resumed attempt records this generation and may write only if job state, token, generation, live lease, task reservation generation, expected checkpoint version, execution status, and owner all still match.
8. If a checkpoint is `dispatching` with no committed result after lease loss, outcome is uncertain. Mark `recovery_required`, deny replay, and require safe tool idempotency evidence or user review. An external action may have completed even if its result was not committed. Never infer success or retry from absence of a ToolExecution row.

Duplicate resume: only `waiting_children`/`resuming` plus the exact terminal delegation and expected checkpoint can move the parent job to `queued`. A unique resume transition key `(parent_execution_id, delegation_id, expected_checkpoint_version)` and CAS ensure one win. The worker claim increments the lease generation, and only that claim can change execution state from `resuming` to `running`. All losing reconciliations reload; terminal/current state is returned with no new dispatch.

Stale workers: every checkpoint insert/pointer update, task result update, edge update, and job finalization includes the current token/generation/expiry and expected revision. A worker that lost its lease cannot write a checkpoint or start another dispatch. A fence check cannot revoke a side effect already accepted by an external tool.

## HIGH-2 — Atomic parent yield and child eligibility

### SQLite boundary

All participating rows are in the current SQLite database. Use a single connection/session and `BEGIN IMMEDIATE` for the yield transaction. SQLite's reserved writer lock serializes writers; there are no row locks. Do not hold this transaction during inference, approval UI wait, tool dispatch, or other external work. WAL readers cannot observe uncommitted child jobs. Configure bounded busy timeout and handle `SQLITE_BUSY` as a failed transaction: rollback, preserve the previous durable running state/lease, and let ordinary fence/recovery decide next action.

Before implementation, refactor heartbeat renewal to one transaction that renews the job lease and task reservation together. Both updates must match the current owner/token/generation and unexpired prior lease; task expiry is set to no later than the renewed job lease. If either conditional update affects zero rows, rollback both and mark ownership uncertain. No dispatch occurs until a later confirmed renewal/fence check. The existing separate renewal calls do not satisfy this invariant.

### Exact parent yield transaction (Y)

Inputs are server-held: owner, parent job ID, worker token, job generation, task ID, reservation token/generation, stable AgentExecution ID, expected checkpoint version, parent step ID, root ID/deadline, normalized request key/hash, and validated child definitions. None of the parent/owner/execution identifiers comes from model/client input.

Execute the following in one `BEGIN IMMEDIATE` transaction, in this fixed logical order. Each update is conditional and must affect exactly one row unless identified as a permitted child insert:

1. Validate global Emergency Stop is inactive and parent cancellation/deadline are clear.
2. CAS parent `BackgroundJob`: owner/id, `state='running'`, exact worker token and ownership generation, `lease_expires_at > now`, cancellation absent.
3. CAS parent `AgentTask`: owner/id/status running, exact reservation owner/token/generation, reservation expiry `> now`, and task's current execution ID matches.
4. CAS parent `AgentExecution`: owner/id/status running, exact current checkpoint version/hash and root/deadline.
5. Validate registry definitions/fingerprints, allowed-child policy, permission and privacy intersections, depth/root budget, owner, context grant and `agent_delegate` budget. Resolve duplicate request first. Identical key/hash returns existing committed batch; it must not create another child or charge quota. Conflicting hash or step request rejects.
6. Insert append-only checkpoint revision with `phase='waiting_child'`, request key/hash and step cursor. Insert the batch request, ordered child task/AgentExecution/job/edge rows, tree references, and safe audit events. Child jobs are inserted `queued` but are uncommitted and therefore cannot be claimed by another connection.
7. CAS parent execution and task to `waiting_children`, attach request/edge and checkpoint version; CAS parent job from running to `waiting_children`, clear worker token and lease expiry while retaining generation as historical fence. Clear the matching task reservation token/owner/expiry in this same transaction. The expected old owner/generation predicates must match.
8. Commit once. Only after commit may child jobs be visible/claimable. The parent is durably waiting and no old parent claim/reservation remains.

The transition may use a temporary `yielding` value inside the transaction for diagnostics, but it must never commit that intermediate state. If any validation, insert, quota update or CAS fails, rollback the entire transaction. Crash before commit leaves the prior running parent and no visible child. Crash after commit leaves a waiting parent and all its queued children. There is no partial yield state.

### Lock/order rules

SQLite has a database-level single writer lock; the order is still fixed to keep service behavior deterministic and reduce lock duration: (1) acquire `BEGIN IMMEDIATE`; (2) parent job CAS; (3) parent task CAS; (4) parent execution/checkpoint CAS; (5) request/root-budget/daily-policy rows; (6) child task and execution rows in ordinal order; (7) child jobs in ordinal order; (8) delegation edges in ordinal order; (9) redacted events; (10) parent wait/release CAS; commit. All services that touch this graph must use the same order. Do not call a nested service that commits independently. Daily limit consumption must participate in this same connection/transaction.

### Transaction boundaries for other operations

- **Heartbeat:** one `BEGIN IMMEDIATE`; renew current job lease and current task reservation with matching token/generation and bounded same expiry; commit both or rollback both.
- **Claim:** one short conditional update from `queued` (or eligible `retry_wait`) to `running`, increment job generation, set token/lease/attempt; then create attempt and set/renew matching task reservation/execution state in that transaction. If the task reservation or execution CAS fails, rollback claim.
- **Child terminal + parent wake:** one `BEGIN IMMEDIATE`; finalize child task/execution/job, set edge terminal/result digest, and CAS parent wait state. If parent has no cancel/stop/deadline issue, set parent job `queued`, task `resuming`, execution `resuming` with a unique resume marker. Otherwise transition parent to cancellation/recovery/timeout and cancel remaining child jobs. Commit all or none.
- **Cancellation:** one bounded tree transaction (tree is capped at eight descendants); persist parent cancellation first; conditionally cancel queued/retry/waiting descendants and set running descendants to `cancellation_requested`. Never clear another generation's lease/reservation. Cooperative workers finalize at their next boundary.
- **Recovery:** bounded sweep in short transactions. Expired claims first become `recovery_required` by exact state/token/generation/observed-expiry CAS; reconciliation then inspects checkpoint and edge/reservation state. It may requeue only proven-safe work. It never resets a `dispatching` checkpoint to ready.

## HIGH-3 — Complete state-transition matrix

Statuses below are shared logical states for AgentTask/AgentExecution and projected to BackgroundJob states where a job exists. `yielding` is transaction-internal and never committed. Edge state is separately listed. Every row uses owner-scoped conditional updates in one short transaction. All referenced state/version/fence predicates are re-read inside that transaction; exactly one CAS wins. A zero-row update is not retried as an unconditional write: reload and either return the already-won outcome or report conflict.

### Parent and child execution/job transitions

| Current state | Trigger | Required owner/fence and CAS checks | Transaction/resulting state | Loser/retry/recovery behavior |
|---|---|---|---|---|
| `queued` | Worker claims root or child | Owner; job queued and due; no cancellation; Emergency Stop inactive; exact task/execution/edge ownership; child fingerprint enabled/current; root deadline live | Claim transaction CAS job `queued→running`, generation `g→g+1`; create attempt; reserve task; execution/task `queued/resuming→running`; lease/reservation same bounded expiry | CAS loser does not execute. Busy/DB failure rolls back claim. Expired deadline goes to `timed_out`, not claim. |
| `running` | Before inference/tool step | Exact job token + generation + live expiry; matching task reservation token/generation/live expiry; owner; execution current checkpoint; cancellation absent; stop inactive; approval and current permission/privacy checks | Commit `dispatching` checkpoint before the external call. Tool/provider work occurs outside DB transaction. | Failed fence/unknown DB outcome blocks dispatch. If already dispatched and result uncertain, `recovery_required`; no blind retry. |
| `running` | Safe step returns | Exact claim + reservation + expected checkpoint version + task revision; no cancellation/stop/deadline; tool result bound to same logical execution/step | Persist sanitized result and append next checkpoint revision `step_completed`; advance cursor; remain `running` | Stale or cancelled attempt cannot write. If result write fails after side effect, checkpoint remains `dispatching`; recovery is uncertain/fail-closed. |
| `running` | Classified transient failure proven before any side effect, or a tool operation with an enforced idempotency key | Exact claim/reservation/checkpoint CAS; retry-safe classification; attempt count below max; no cancellation/stop/deadline; idempotency key stable for the same logical step | One transaction writes `retry_wait`, bounded exponential `next_retry_at`, clears matching lease/reservation, and records attempt outcome; execution remains resumable at unchanged safe checkpoint | Retry only after due time and a new lease generation. If dispatch may have started without tool idempotency proof, transition to `recovery_required`, never retry. |
| `running` | Parent requests one delegation batch | All Y protocol predicates above | `running→yielding` only inside transaction, then parent job/task/execution `waiting_children`; clear lease/reservation; child rows/jobs and edges committed together | Any failure rolls back all. Duplicate same request/hash returns committed existing batch; changed request conflicts. Child is not visible before commit. |
| `running` | Child waits for exact human approval | Current claim/reservation/checkpoint; exact child execution/task/step/action/resource/payload; no dispatch occurred; owner and privacy/fence/stop checks | One transaction persists approval requirements and checkpoint; job/task/execution `waiting_approval`; clear lease/reservation, leave no sensitive dispatch in flight | Approval mismatch/unknown denies. Expired approval deadline transitions to timed_out/failed; no automatic approval. |
| `waiting_approval` | All exact approvals approved | Owner; exact approval bindings and unconsumed status; matching execution/checkpoint/deadline; stop inactive | One transaction consumes/records approval outcome and moves job `queued`, task/execution `resuming`; next claim gets new generation | Denied/revoked/expired approval fails or cancels child, according to explicit result; no approval reuse. Duplicate wake is no-op. |
| Child `succeeded` | Child terminal transaction finds parent waiting | Child current claim/task/execution/edge; exact owner and parent checkpoint; child result persisted; parent wait marker/checkpoint; parent cancellation/deadline/stop state checked | Child job/task/execution `succeeded`; edge `succeeded`; parent checkpoint references exact edge/version. Parent becomes `resuming/queued` if permitted, otherwise cancelled/timed_out/recovery_required | One parent CAS wins. Reconciliation replay sees terminal edge/advanced checkpoint and is no-op. Parent replays no completed steps. |
| Child `failed` | Child terminal transaction | Same child fence and edge/parent identity checks; safe error classification; parent policy pinned | Child `failed`; edge `failed`; parent fail-fast `failed` or `resuming` with explicit partial result per persisted policy; no implicit re-run | Competing cancel/timeout CAS wins if already committed. Completed siblings remain recorded and are not replayed. |
| Child `cancelled` | Child terminal transaction | Exact child ownership/edge; cancellation reason and parent marker read under transaction | Child/edge cancelled; parent cancellation cascade is terminal; child-only cancellation applies pinned fail-fast/partial policy | Stale completion cannot overwrite cancellation. If external outcome uncertain, store safe uncertainty classification. |
| `waiting_children` | Child terminal/recovery reconciliation | Exact parent execution, edge, `parent_checkpoint_version`, owner, request/hash, terminal child; no newer checkpoint/resume marker | CAS parent `waiting_children→resuming`, job `waiting_children→queued`, task `waiting_children→resuming`; record one resume marker | Duplicate callback/recovery loses CAS and returns current state. If parent cancel/stop/deadline won, do not queue. |
| `resuming` | Worker claims parent job | Job queued and due; resume marker and checkpoint match; lease generation CAS; owner; deadline/stop/cancel checks | Claim and attempt transaction transitions job/task/execution to `running`; increments generation/resume count; no new AgentExecution | Duplicate claim loses. Invalid checkpoint or missing terminal child goes `recovery_required`; no step runs. |
| `queued` / `retry_wait` | Owner requests cancellation | Authenticated owner; exact job/task/tree; CAS current queued/retry state and no terminal state | Job/task/execution and edge become `cancelled`; queued child jobs cancelled in bounded transaction | Completion/claim that serialized first wins its CAS. If claim won, cancellation becomes cooperative running cancellation. |
| `running` | Owner requests cancellation | Owner and exact job; CAS `running→cancellation_requested` with cancellation timestamp while retaining current token/generation for cooperative fence observation | Worker sees cancellation before next dispatch; after in-flight call returns, transaction finalizes cancelled and marks outcome uncertain if needed | If completion transaction won before cancellation, cancellation sees terminal and is rejected/no-op. A running external call is not rolled back. |
| `waiting_children` / `waiting_approval` / `resuming` | Parent cancellation | Owner; exact parent logical execution; CAS nonterminal state to cancellation requested/cancelled; enumerate bounded descendants under same writer lock | Parent becomes cancelled; queued/waiting descendants cancelled; running descendants marked cancellation requested; edge states updated | Child completion before this transaction may have made parent resuming; this CAS may still cancel before a new claim. If cancellation commits first, child completion cannot requeue parent. |
| Any nonterminal state | Deadline expires | Owner/root ID; `deadline_at<=now`; expected state/checkpoint and generation; no terminal state | Job/task/execution `timed_out`; request cancellation for running descendants; queued/waiting children cancelled; preserve exact in-flight outcome as uncertain | A completion committed before deadline CAS remains recorded. If deadline CAS wins, no subsequent dispatch/resume; already-started operation may finish but cannot make the logical execution succeeded. |
| `running` or `cancellation_requested` | Lease expires or ownership becomes uncertain | Exact observed token/generation/expiry and state CAS; task reservation generation/expires checked; worker no longer owns live lease | Job/task/execution `recovery_required`; clear only matching expired token/reservation; retain checkpoint and attempt. No worker can claim this state. | A heartbeat that atomically renews first makes recovery CAS fail. Recovery that changes state first makes renewal fail. Stale worker cannot commit. |
| `recovery_required` | Reconciler finds safe `ready`/completed checkpoint | Owner, root deadline, exact old generation/expiry, matching reservation released/expired; no uncommitted external side effect; child/edge state consistent | CAS to `queued` or `waiting_children`/`resuming` as checkpoint dictates; new worker gets a new generation | Bounded periodic retry on DB errors; duplicate sweep no-op. Do not infer new attempt identity from old lease. |
| `recovery_required` | Reconciler finds `dispatching` without result or inconsistent lineage | Exact owner/execution/checkpoint/hash; no proof of operation outcome or mismatched edge | Fail closed to `failed`/manual-review terminal classification (or remain nonclaimable `recovery_required` until operator decision); never auto-replay | No retry unless the exact tool declares and enforces an idempotency key and policy authorizes safe retry. |
| `completed`, `failed`, `cancelled`, `timed_out` | Any later claim, cancel, recovery or child callback | Terminal state predicate | No transition; append safe attempted-transition event only where appropriate | Return terminal result/no-op. Never return a terminal state to queued/running. |

### Delegation edge transitions

`admitted → queued → running → succeeded|failed|cancelled|timed_out|recovery_required`. Child execution can use `waiting_approval` or `waiting_children` as nonterminal states. Edge and child job updates occur in the same terminal/wait transaction. Edge updates are CAS against exact current status and parent checkpoint version. A terminal edge never returns to queued/running. Parent cancellation may set an active edge to `cancellation_requested`; a late child outcome is retained as factual outcome metadata but cannot wake a cancelled parent.

### Race winner rules

- **Cancellation vs child completion:** SQLite writer serialization plus status CAS decides. If completion commits first, parent becomes resuming/queued; cancellation can still win against that nonterminal state before claim. If cancellation commits first, parent cannot be requeued. A running child may report an uncertain in-flight outcome, but cannot trigger parent resume.
- **Deadline vs completion:** whichever transaction commits first determines logical terminal status. Deadline first blocks later success finalization; completion first is durable and later timeout is a no-op.
- **Emergency Stop vs admission/claim/resume:** check persisted stop state inside each write transaction. Stop first denies admission/claim/resume; admission/claim first may proceed only to the next dispatch boundary, where stop is checked again. Stop activation cancels queued/waiting work and marks running work cooperatively cancelled. There remains a check-to-external-call race.
- **Heartbeat vs recovery:** heartbeat renews job and task leases atomically. If renewal commits first, recovery's exact observed-expiry CAS fails. If recovery commits first, heartbeat state/token CAS fails and the worker loses ownership.
- **Child completion vs recovery sweep:** both use edge/parent state and checkpoint version CAS. One advances parent; later reconciliation observes the new version/state and does nothing.
- **Two resume claims:** only one queued→running CAS can increment generation; the loser performs no inference or dispatch.

## MEDIUM design questions — resolved

### 1. Multiple-child idempotency

One parent step/checkpoint may issue one immutable batch of 1–3 children. The batch has a backend-generated request ID and a stable idempotency key derived from the parent logical execution, checkpoint version, step ID and canonical model request key. Canonical hash covers ordered child IDs/versions/fingerprints, typed objectives, privacy/context grant identifiers, and requested dependency order. Identical retry returns the same batch/children. Different content at the same key or another batch for the same step/checkpoint is rejected. No child row is inserted and no quota is charged for a rejected or duplicate request.

Children are admitted in stable ordinal order, but the worker executes one at a time. A child batch is not parallel fan-out. Parent resumes only when all required children are terminal, unless the persisted failure policy explicitly allows a bounded partial result.

### 2. Root-scoped resource limits

Persist immutable `root_execution_id` on each execution, job/edge relation and batch. Under the same serialized admission transaction, count all root descendants and active nodes, including queued, retry-wait, running, cancellation-requested, waiting-child and waiting-approval states. A child cannot establish a new budget root or reset a deadline. Enforce the minimum of inherited parent allowance, root allowance, current policy and global queue limit.

### 3. Delegation daily budget

Use existing `DailyPolicyLimit` action type `agent_delegate`, with a conservative default of **5 newly admitted child executions per owner per quota day**, disabled/missing policy denying delegation. For a batch, reserve/charge one unit per newly admitted child in the same transaction as the idempotency record and child rows. If any child insert, edge, parent yield, or transaction commit fails, SQLite rollback refunds the reservation automatically. After commit, the unit remains charged even if the child later fails, is cancelled, times out, or the parent is cancelled; this prevents quota churn and reflects accepted work. Identical retries cost zero. A later quota-day retry of an already committed request still returns the existing batch and costs zero. No post-commit refunds.

### 4. Approval safety

Create the child's stable AgentExecution during admission (status queued) so approval can bind to an immutable ID. Every ApprovalRequest for a delegated tool includes owner, delegation ID, parent execution ID, child execution ID, child task ID, step ID, child agent ID/version/fingerprint, exact action, resource and canonical payload hash. Bind approvals to one operation and consume once. Legacy/unbound approvals cannot authorize delegated work. Approval approval/wake moves `waiting_approval→resuming` only when all exact requests are approved, unexpired, unconsumed, and the parent/child, stop, lease/checkpoint and privacy constraints still match. Parent/sibling approvals never propagate.

### 5. Context revocation

Default context grant is none. Explicit grant records are owner-scoped and versioned. Materialize only a minimized, bounded projection; store grant ID/version, source privacy classification and projection digest in the execution/checkpoint, not arbitrary source prompts or credentials.

- Revocation while a child is queued/waiting: the admission/claim transaction observes inactive or changed grant version, cancels the child and prevents dispatch.
- Revocation while running: each next inference/provider call and tool dispatch revalidates grant version. A mismatch prevents further use and transitions child to cancellation/recovery-safe terminal state.
- Revocation after a provider has already received context cannot retract that input. The current in-flight call may finish; no later call uses it. Record this limitation and keep private-derived context local-only regardless of grant.
- No live memory search is allowed under a stale grant. A resume must validate its pinned projection and current revocation state.

## Conservative defaults for ORBIT

These are policy ceilings for a first implementation, not measured performance claims:

| Limit | Default | Definition/enforcement |
|---|---:|---|
| Delegation depth | 2 edges below root | Root depth 0; child depth parent+1; atomic ancestry check. |
| Children per parent execution | 3 total | Across all steps, not per step; batch size also max 3. |
| Descendants per root | 8 total | Includes all nested and terminal descendants for abuse/audit budget. |
| Active jobs per root | 8 | Queued, retry, running, cancellation-requested, waiting-child/approval. |
| Concurrent active executions/inference | 1 globally | Existing sequential worker; never parallel inference. |
| Per-owner delegation budget | 5 new child executions/day | `DailyPolicyLimit(agent_delegate)`, fail closed if absent/disabled. |
| Child execution deadline | 300 seconds | Absolute from first claim; resume/lease changes do not reset it. |
| Parent total deadline | 900 seconds | Absolute root deadline across all children, waits and resumptions. |
| Parent wait deadline | 600 seconds | Absolute per child batch, also bounded by root deadline. |
| Approval wait deadline | 300 seconds | Exact approval only; expiry fails/cancels, never broadens approval. |
| Child typed objective + context | 4,000 Unicode characters | Total after projection/redaction. |
| Child result to parent | 2,000 Unicode characters | Bounded, typed, provenance-tagged, untrusted; no executable authority. |

Depth, counts, active states and deadlines are inherited monotonically. A nested child cannot reset or enlarge them. Limits are independent from the existing global pending-job cap. Actual target hardware tests must validate latency/resource behavior before making performance claims.

## Crash walkthroughs

| Crash point | Durable state | Recovery behavior |
|---|---|---|
| Before yield transaction begins | Parent remains running with current lease/reservation/checkpoint; no child records | Lease continues; worker may retry admission only under same key/checkpoint. |
| During yield before commit | SQLite rolls back all writes; parent running and no visible child | Lease/recovery path resumes from previous checkpoint. Same request can be retried; no quota charge persists. |
| Immediately after yield commit | Parent waiting, exact batch/children queued, lease/reservation cleared | Worker claims one child. Parent cannot dispatch. |
| Child claim transaction before commit | Claim/attempt/reservation changes roll back | Child remains queued; next bounded poll may claim. |
| Child tool intent checkpoint committed, before call | `dispatching` checkpoint exists | If a trusted tool-specific protocol proves not dispatched, it may safely reset; otherwise recovery-required, no automatic replay. |
| External call accepted, process crashes before result commit | `dispatching`, no result checkpoint; external outcome uncertain | Mark recovery-required/manual review or use proven tool idempotency. Never blindly repeat. |
| Child terminal transaction commits | Child terminal + edge result + parent requeue/wait outcome all durable | Parent resumes from exact checkpoint or remains terminal; reconciliation is idempotent. |
| Parent resume claimed, crash before next step | New attempt/generation, checkpoint unchanged at next step | Expired lease recovery reclaims only safe `ready` checkpoint; logical AgentExecution ID remains unchanged. |
| Parent resume claimed with malformed/missing edge/result | Parent nonclaimable `recovery_required` | Fail closed; do not invent child result or cursor. |

## SQLite migration and compatibility

Use additive `create_all` plus explicit idempotent `ALTER TABLE`/index creation consistent with `backend/app/core/database.py`. Candidate additions are new `agent_execution_checkpoints`, `agent_execution_attempts`, `agent_delegation_requests`, and `agent_delegations` tables; nullable/additive execution root/checkpoint/deadline/wait fields; nullable delegation/run/checkpoint fields on ApprovalRequest and ToolExecution if required; and state values enforced in services. Add unique/check/lookup indexes and `RESTRICT` lineage FKs. Replace the existing partial active-resource unique index with an additive drop/recreate migration whose active-state predicate also includes `waiting_children`, `waiting_approval`, `resuming`, `cancellation_requested`, and `recovery_required`, so a parked or uncertain task cannot be enqueued a second time. Verify index replacement and rollback behavior against a disposable legacy database. SQLite FK enforcement is already enabled on connections.

Do not rebuild AgentExecution to add an FK to its existing parent column. Do not backfill historical checkpoints or ancestry. Existing tasks without a new protocol checkpoint may continue existing compatibility paths, but they cannot be resumed or delegated as if a checkpoint existed. A legacy running task/job encountered during rollout must enter recovery-required and fail closed unless its side-effect outcome is known; do not fabricate a `ready` checkpoint. New background execution creates one logical AgentExecution and initial checkpoint transactionally. Synchronous execution remains nondelegating and retains its current route until a separately tested compatibility change is authorized.

Preserve AgentExecution and ToolExecution history indefinitely. Keep existing append-only triggers/events. Do not cascade-delete executions, delegations, checkpoints, attempts or linked audit records. Migration verification must use disposable fresh and representative legacy databases, assert row preservation, FK/index presence, rollback behavior, and old synchronous/API compatibility.

## Practical implementation sequence and acceptance criteria

Each milestone needs separate authorization. Do not combine all work into one change.

### M0 — Checkpoint and lease/reservation protocol (first implementation milestone)

Implement stable execution/checkpoint/attempt persistence, atomic heartbeat renewal of job+task reservation, exact CAS helpers, non-dispatchable recovery-required state, and parent yield transaction primitives behind delegation-disabled code paths. Do not create/execute child agents yet.

**Acceptance:** fresh/legacy migration probes preserve rows; one logical AgentExecution ID survives multiple worker generations/restarts; checkpoint versions are unique/monotonic; two resume attempts produce one winner; lease-renewal fault rolls back both job/task expiry; yield crash before commit leaves no child/partial state; stale token/generation/checkpoint cannot write; `dispatching` recovery never automatically replays; existing sync/background security tests pass.

### M1 — Deterministic child admission (no child dispatch)

Add typed request/batch, controlled registry child allowlist, immutable child identities, strict permission/privacy snapshot, context-none default, idempotency/hash, root count/depth/capacity checks, and daily quota in one transaction. Persist child task/execution/job/edge atomically but keep worker unable to dispatch delegated job types.

**Acceptance:** identical concurrent key/hash creates one batch and one quota charge; changed hash, unknown/disabled/version-mismatched agent, owner mismatch, permission/privacy widening, exceeded nested limits, stopped system or absent quota creates no partial records and no charge; parent is never waiting without its durable child rows; no client-supplied parent identity is trusted.

### M2 — Child execution and approval-safe suspension

Enable one child at a time through the existing sequential worker, ToolRegistry and SecurityAuthority. Add exact child approval binding and durable waiting-approval/wake behavior before enabling any definition that may contain sensitive tools. Add context version checks and typed bounded results.

**Acceptance:** actual production path creates a stable child execution; approval cannot cross owner/task/step/parent/child/edge/action/resource/payload; legacy approval is rejected; missing/changed context grant blocks dispatch; emergency stop and cancellation block next dispatch; child output is marked untrusted; child failure and uncertain side effect do not cause unsafe automatic retry.

### M3 — Parent resume, cancellation and recovery

Complete atomic yield, terminal child plus parent wake, parent checkpoint resume, tree cancellation, deadline handling, bounded startup/periodic reconciliation and safe partial/fail-fast semantics. Keep one worker/inference slot.

**Acceptance:** crash probes at every documented transaction boundary; child terminal never leaves parent permanently waiting; concurrent cancellation/completion/deadline/stop/recovery yields one CAS winner; duplicate resume produces one dispatch sequence; stale generations cannot update state; 250+ waiting/expired rows reconcile in bounded batches; uncertain dispatch remains non-retryable.

### M4 — Bounded nested delegation and independent review

Enable depth ≤2 and root-scoped nested accounting after one-child lifecycle is stable; complete redacted append-only lineage and UI/API visibility. Run adversarial owner, privacy, approval, recursion, quota, migration, emergency-stop and recovery review.

**Acceptance:** nested limits cannot be reset by child/resume; exact root→parent→child→ToolExecution trace; all event payloads are redacted; full backend/desktop/TypeScript/build and isolated migration suites pass; independent review has no unresolved high findings. No parallel inference is included.

## Remaining risks

- No transaction can atomically include an external OS/provider side effect. A crash after acceptance but before result commit remains uncertain; fail closed and do not claim exactly-once execution.
- Emergency Stop/cancellation can race just after the final check and before the external call. They prevent subsequent dispatch and resume, not guaranteed rollback of an already-started operation.
- SQLite's writer serialization and bounded CAS are valid only for the current single-process deployment. Multiple backend processes or external database writers require a separate design.
- A context provider may already have received a granted projection before revocation. Revocation blocks subsequent calls but cannot retract an in-flight prompt.
- Existing append-only ToolExecution linkage means execution history deletion/pruning remains incompatible. Retain records and budget storage accordingly.
- Defaults and hardware limits remain provisional until actual target-machine testing; no local/cloud model or performance claims are made here.

## Resolution summary

| Review item | Resolution |
|---|---|
| H-01 stable identity/checkpoint | One stable AgentExecution per logical task; separate append-only attempt IDs and monotonic lease generations; append-only versioned checkpoints and one CAS resume marker; uncertain dispatch is non-retryable. |
| H-02 atomic yield | One `BEGIN IMMEDIATE` transaction validates and clears job lease plus task reservation, commits checkpoint/wait, and creates child rows; child queue visibility begins only at commit. Heartbeat renewal must become atomic across both lease rows. |
| H-03 state machine | Complete state/CAS matrix and race winners defined; recovery-required is nonclaimable; terminal states cannot reopen; child completion and parent wake are one transaction. |
| M-01 multi-child idempotency | One ordered, hashed batch per parent step/checkpoint; identical replay is free/idempotent; conflicting replay rejects. |
| M-02 root limits | Immutable root ID and inherited absolute deadlines; count nested and waiting states under serialized transaction. |
| M-03 daily budget | Charge one per new child in the admission transaction; rollback pre-commit; no post-commit refund; duplicate retry costs zero. |
| M-04 approvals | Child execution ID exists before dispatch; approval binds exact owner/edge/parent/child/task/step/definition/operation; durable wait before sensitive execution. |
| M-05 revocation | Queue-time and every future inference/dispatch revalidate grant version; queued work is cancelled; running work stops at next boundary; in-flight provider use cannot be retracted. |

**Gate:** this is a design proposal. Stop here and wait for explicit approval before M0 or any other implementation.
