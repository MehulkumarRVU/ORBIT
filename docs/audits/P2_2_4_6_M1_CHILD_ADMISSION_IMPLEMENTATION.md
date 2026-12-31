# P2.2.4.6 M1 — Deterministic Child Admission Foundation

**Status:** Implemented; automated verification is in progress. This milestone persists a bounded child batch and yields its parent transactionally. It does not execute children or resume parents.

## Scope and outcome

The implementation adds an internal Python admission service in `backend/app/agents/delegation.py`. It has no public API route and is not called by the existing orchestrator. Consequently, current user-facing tasks cannot request delegation. M1 establishes the persistence and security boundary for a later, separately authorized milestone.

The default `orbit.generalist` definition remains delegation-denied. A controlled registry entry must explicitly opt into delegation policy version 1 and list permitted child agent IDs. Agent definitions remain code-controlled and immutable by ID/version fingerprint. Child definition IDs, versions and fingerprints are resolved server-side and must match `AgentDefinitionVersion` before admission.

## Transaction and lifecycle

`admit_children` receives a server-created `AgentExecutionContext`, task reservation and live `JobLeaseFence`; owner, parent task, job and execution identifiers are cross-checked against persisted state. The method validates the current checkpoint and step, emergency-stop state, registry policy, bounded request content, privacy and category intersection, root/parent limits, owner queue capacity and the configured daily delegation policy.

The method uses SQLite `BEGIN IMMEDIATE` and one transaction. It records an immutable request/idempotency row, child tasks, admitted child executions, queued delegated job rows, lineage edges, and a new append-only `waiting_child` checkpoint. It then compare-and-sets the parent execution/task/job to `waiting_children` and releases only the matching task reservation and job lease. Child records are not visible until commit. A failure rolls back quota, child rows, checkpoint and parent transition together.

An identical idempotency-key/hash retry returns the existing batch without another budget charge. Reuse with different content is rejected. Only one batch can be admitted for a parent step/checkpoint. Requests are normalized to Unicode NFC and bounded to 2,000 characters per child and 4,000 characters per batch; credential-like text is rejected.

The worker explicitly excludes `delegated_agent_task_execution` from its claim query. Admitted child jobs therefore remain queued and cannot dispatch in M1. A waiting parent remains waiting until a future child-execution/resumption milestone; it can be cancelled through existing owner cancellation, which also cancels its admitted queued children. Emergency Stop terminalizes queued jobs and delegation edges. No completion, result aggregation or automatic parent resume is implemented.

## Permission, privacy and safety boundaries

- Child capabilities are intersected with the parent definition. Effective tool categories are further intersected with the server-held parent execution context.
- Child provider preference and privacy ceiling cannot exceed the parent context and persisted parent ceiling. A local-only parent records local-only child routing. Context access is fixed to `none`; no conversation or memory is copied.
- Missing/changed/disabled registry definitions, unknown IDs, mismatched owner or execution identity, invalid checkpoint, missing Emergency Stop state, absent/disabled/exhausted `agent_delegate` DailyPolicyLimit, and invalid parent/child limits fail closed.
- SecurityAuthority is checked in the same transaction using the existing green `agent_runtime` authorization boundary; the persisted Emergency Stop state is checked directly as well. Daily delegation quota is charged once per newly admitted child in the same transaction. The shipped default registry cannot reach admission because it has no child allowlist.
- Admission does not authorize any tool. Child jobs are unclaimable, child task plans begin with no steps, and future child execution must revalidate SecurityAuthority, ToolRegistry, exact approvals, current Emergency Stop and policy limits at dispatch.
- Request rows and checkpoints are protected by SQLite append-only triggers. Tool execution and parent/child execution history are retained; no history pruning was introduced.

## Data and migration

Additive SQLite metadata includes:

- `AgentExecution.root_execution_id` and `delegation_depth`.
- `AgentDelegationRequest`, with owner/parent/step/checkpoint, request key/hash and child count; unique constraints prevent duplicate step admission and idempotency-key reuse.
- `AgentDelegation`, the canonical child lineage edge, with pinned child agent identity, permission/privacy snapshot, context-none setting and unique child task/job/execution references.
- Nullable `AgentExecutionCheckpoint.delegation_request_id` and an index.
- `waiting_children` in the active-job resource index and legal job transition trigger.

Existing root executions are backfilled with `root_execution_id = id`; historical records with an existing parent but no provable root remain unset and fail closed for admission. Existing checkpoint rows receive a nullable request reference; no historical child relationships are fabricated. `init_db` creates the additive tables/indexes/triggers and is idempotent. Existing job/task/execution records and audit rows are preserved.

## Verification

- Focused admission suite: **10 passed**. It covers atomic yield and child persistence, idempotent replay and single quota charge, changed-content rejection, missing quota, parent allowlist denial, changed child definition fingerprint, concurrent identical admission, Emergency Stop denial, worker non-claimability, repeated schema initialization, uncertain-fence denial, parent task identity drift, and parent cancellation propagation.
- Full backend suite: **162 passed in 84.27 seconds** (`python -m pytest -q --basetemp .pytest-tmp-p246-final4 -o cache_dir=.pytest-cache-p246-final4`).
- Desktop suite: **18 passed across 3 files**.
- TypeScript and production frontend build: passed (`npm.cmd run build`, Vite transformed 1,590 modules).
- `git diff --check`: passed at final review.
- Backend tests use disposable SQLite databases. No production database or external side effect was used.

## Limitations and remaining risks

- There is no user-facing or orchestrator delegation call path, no child execution, no child approval lifecycle, no context grants, no result handling and no parent resume/recovery protocol after child completion.
- The current worker is sequential and M1 intentionally leaves delegated jobs unclaimed. The admission foundation is not a usable end-to-end multi-agent feature and is not production-ready by itself.
- The SQLite transaction provides a single-process writer serialization boundary. Multi-process worker deployment is not approved.
- Child privacy/permission snapshots must be enforced again at a future provider/tool dispatch boundary; persistence alone is not authorization.
- An already-dispatched external side effect cannot be revoked by cancellation or Emergency Stop. Existing uncertain-side-effect handling remains fail-closed.

## Changed implementation areas

- Agent registry delegation policy/version fingerprint fields.
- Additive execution lineage, delegation request/edge and checkpoint schema.
- Internal transactional child admission and worker claim exclusion.
- Parent/child waiting cancellation and Emergency Stop propagation.
- Isolated regression tests and schema table-set expectation.
- README, TECH and PROJECT_STATUS documentation.

No Git staging, commit or push was performed.
