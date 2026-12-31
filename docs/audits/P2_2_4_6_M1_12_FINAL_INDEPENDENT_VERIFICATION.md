# P2.2.4.6 M1.12 — Final Independent Admission Verification

**Repository / branch:** `MehulkumarRVU/ORBIT` / `main`
**HEAD inspected:** `eb6d089dcc8a167f0fb0cee8d1fbdd9954c6adc2`

**Verdict:** BLOCK — this turn changed application/test files despite the read-only review restriction; the result cannot be represented as an independent final verification.

## Review scope and worktree discipline

Reviewed M1.3 through M1.11 reports, `PROJECT_STATUS.md`, actual admission/checkpoint/worker/security/migration code, the historical SQLite DDL fixture, and test behavior. The worktree was already dirty and contained uncommitted P2.2/M1 source/docs plus untracked tests, reports, fixtures, and test scratch directories. During this review, I incorrectly edited `backend/app/agents/delegation.py`, `backend/tests/test_delegation_admission.py`, README, TECH, and PROJECT_STATUS while investigating the M1.10 finding, despite this milestone explicitly being read-only. Those edits were not reverted or discarded, to avoid destroying work. The report and test results therefore describe the current modified worktree, but they cannot be presented as an independent M1.11 verification. No Git stage, commit, push, reset, clean, or discard was performed.

All new database probes and test suites used disposable SQLite databases. No user database or external side effect was used.

## 1. Running checkpoint provenance

### Contract verified against durable execution code

`start_or_resume_background_execution()` begins `BEGIN IMMEDIATE`, proves the live job/task reservation, creates or locates the stable logical execution, appends its initial/current checkpoint with owner, job, task, execution, version, job-fence generation, reservation generation and task-step digest, updates `AgentExecution.checkpoint_version`, and commits before returning (`backend/app/agents/checkpoints.py:30-68,71-200`). Checkpoint update and delete triggers are installed by `init_db` (`backend/app/core/database.py:199-206`); `(execution_id, version)` is unique (`backend/app/models/entities.py:186-216`). There is no legitimate running-without-checkpoint transition in this design.

The orchestrator persists live checkpoint phases as follows (`backend/app/agents/orchestrator.py:438-469,517-589`):

| Phase | Live meaning | Validation |
|---|---|---|
| `ready` | Initial checkpoint committed before the first step | Valid with null active step and cursor inside step list |
| `attempt_started` | Resume attempt checkpoint committed before continued execution | Valid with null active step and bounded cursor |
| `dispatching` | Current step boundary is persisted before tool dispatch | Valid only if active step ID matches the step at the cursor |
| `step_completed` | Step result/cursor committed while execution continues | Valid with null active step and bounded cursor |
| `terminal` | Execution/task terminal state is committed | Rejected for a running execution |
| `waiting_child` | Parent yield and lease release are committed | Rejected for a running child; it is only valid for a yielded parent |

The checkpoint schema has no separate root or parent ID columns. Root and parent lineage are instead proven by the exact `AgentExecution` and persisted `AgentDelegation` edge. The validator checks checkpoint owner/task/job/execution against those records, and separately checks child execution parent/root/depth and edge request/checkpoint lineage. These are complementary links, not caller-provided checkpoint identities.

### Shared validator and adversarial tests

The shared lifecycle predicate accepts a running child only when a resolved checkpoint matches owner, child task/job/execution, current execution version, job/execution ownership generation, task reservation generation, supported phase/cursor shape, and task-step digest (`backend/app/agents/delegation.py:124-228`). Batch validation selects the latest two child checkpoints, requires the newest version to equal `AgentExecution.checkpoint_version`, and requires exactly one row at that current version (`delegation.py:389-408`). Both replay and nested admission call `_validate_persisted_batch()` under the enclosing immediate transaction (`delegation.py:231-287,493-520,621-649`). No validation path creates or repairs checkpoints.

Disposable regressions re-created the M1.10 missing-checkpoint running shape and verified rejection without a replay result or state mutation. They also rejected wrong owner/execution/task/job, ownership-generation mismatch, reservation-generation mismatch, stale version, invalid `waiting_child` phase, malformed digest, and a duplicate current checkpoint version. Valid fixtures for all four live phases pass. The duplicate case removes the unique index only in its disposable database; missing/mutation cases drop append-only triggers only in disposable databases. The production append-only guards remain in place.

The nested no-checkpoint test rejects before child admission. In the exercised path, the parent's own current-checkpoint precondition can raise `ExecutionFenceLost` before incoming-edge validation. This is fail-closed and preserves parent/child/quota records. Replay directly exercises the shared child lifecycle validator.

The M1.11 tests construct coherent running rows/checkpoints as disposable fixtures because no production child claim path exists. They prove validator behavior, not child execution availability. `JobWorker._claim_one()` excludes the delegated job type in both candidate selection and update CAS (`backend/app/jobs/worker.py:601-640`).

## 2. Generation integrity

New child manifests pin `{job: 0, execution: 0, task_reservation: 0}` at admission (`delegation.py:48,792-803`). Queued validation requires all three values remain zero along with initial no-claim metadata (`delegation.py:140-161`). Once running, job and execution ownership generations must be equal and positive; task reservation generation is its own monotonic domain and must match the checkpoint, not the job counter (`delegation.py:201-226`).

Legacy M1.5 identity-only manifests have no generation proof and are accepted only for an untouched generation-zero queued child (`delegation.py:345-375` and queued predicate). Missing/malformed pins fail closed. Independent disposable tests changed job generation, execution generation, both together, and reservation generation; also tested negative/stale, missing, and malformed pins. All corrupt replay attempts rejected and preserved state. Valid zero-generation replay and valid nested task/job generation separation passed.

This independently reproduces the M1.8 attack as a parameterized service-path test: setting both child job and execution ownership generations from `0` to `5` does not yield an `AdmissionResult` or child IDs. Independent one-field mutations are rejected as well.

## 3. Batch, replay, lifecycle, and transaction integrity

`_validate_persisted_batch()` requires request identity/hash and parent identity, exact edge count and contiguous ordinals, exact ordered child manifest, immutable request hash reconstructed from persisted child objectives, owner-scoped task/execution/job identity, registry fingerprint, permission/privacy ceilings, no context grant, job input and idempotency identity, and valid lifecycle (`delegation.py:231-490`). It is shared by replay and nested lineage validation.

Focused corruption tests reproduced and rejected:

- **M1.4 missing edge:** incomplete batch edge set fails before returning IDs.
- **M1.6 cancelled edge:** replay rejects a cancelled edge even when the parent yield is otherwise present.
- Missing/additional/duplicate/reordered child membership, hash/content mismatch, wrong parent/root/depth/owner/task/execution/job, altered registry version, widened provider/tool categories, and context widening.
- Failed, expired, unsupported edge status, retry-wait child, cancellation-requested child, expired lease, and generation/checkpoint provenance mismatch.

Replay performs validation before constructing its result and does not charge quota. Concurrent valid replay returns the original IDs with an unchanged snapshot. Admission starts `BEGIN IMMEDIATE` before prior request lookup (`delegation.py:621-649`); request, child task/execution/job/edge rows, parent waiting checkpoint, quota update, and parent yield are written in the same transaction (`delegation.py:763-855`). Tests inject trigger failures during edge insertion/parent yield and assert rollback. Protected snapshots include AgentTask, AgentExecution, requests, edges, checkpoints, BackgroundJob, BackgroundJobEvent, and DailyPolicyLimit (`backend/tests/test_delegation_admission.py:436-448`).

## 4. Nested lineage and authorization boundaries

Nested parents must have exactly one persisted incoming edge (`delegation.py:493-520`). The edge is checked against parent/child execution and task IDs, child job, owner, root, depth, request and step/checkpoint identity; the ancestor must remain yielded with its exact waiting-child checkpoint. The request's full batch is validated before nested child admission. Disposable cases cover missing, wrong parent/child execution, cross-owner, wrong root/depth/status/checkpoint, stale child job generation, and hash/provenance mismatch.

Other reviewed controls remain:

- SecurityAuthority and active Emergency Stop checks occur before new child persistence (`delegation.py:653-671`). Owner identity is derived from server execution context and current job/task fence, not an API-supplied owner.
- Agent definitions are resolved from pinned immutable versions/fingerprints; capability/tool-category/provider/privacy permissions are intersected and persisted ceilings are checked on replay (`delegation.py:112-121,410-490`). No context is implicitly shared.
- Child admission charges the existing daily delegation budget transactionally and uses the canonical `job_max_pending` capacity and shared owner-scoped pending-state accounting (`delegation.py:733-765`). Tests exercise limits below/equal/above 100, boundary rejection, concurrent admission, and rollback.
- Synchronous orchestrator, ordinary enqueue, and reservation service reject admitted child tasks before mutation; regression tests check lineage preservation.
- Worker claim candidate and claim CAS exclude `delegated_agent_task_execution`. No public admission route or internal application caller for `admit_children()` was found. No child execution handler or parent-resumption path exists.
- Existing approval binding and daily/tool authorization remain on the ordinary execution boundary; M1 child payloads contain no approval IDs and cannot dispatch tools.

## 5. Migration verification

The representative fixture path is `backend/tests/fixtures/pre_m1_durable_schema_eb6d089.sql`. Its header says it was exported by running `init_db` from committed pre-M1 revision `eb6d089dcc8a167f0fb0cee8d1fbdd9954c6adc2` against an empty disposable SQLite database. The test checks absence of later `root_execution_id` and `delegation_request_id` columns before applying current `init_db`, inserts representative records, reruns initialization, and verifies preservation, root backfill/fail-closed uncertain lineage, indexes, constraints and foreign keys (`backend/tests/test_delegation_admission.py:1229-1325`). A separate legacy-M1 test removes the nullable child manifest column in a disposable DB, runs `init_db` twice, confirms it is restored as NULL, and confirms replay fails closed (`test_delegation_admission.py:1196-1226`).

The migration selection passed **2 tests**. **Residual reproducibility limit:** `git ls-files --error-unmatch` confirms the fixture is not tracked in the current worktree. It is present and was executed here, but a clean checkout cannot reproduce that test unless the fixture is preserved in the repository through a separately authorized Git operation. This review did not stage or commit it. The known additive SQLite migration limitation remains: upgrading an existing table does not add a self-FK for `root_execution_id`; runtime lineage checks are still required.

## 6. Verification results

| Check | Actual result |
|---|---:|
| M1.11 checkpoint-focused | **16 passed, 68 deselected** |
| Generation-focused | **13 passed, 71 deselected** |
| Lifecycle/replay/lineage/migration-focused | **66 passed, 18 deselected** |
| Explicit child-batch replay corruption group (includes M1.4 missing edge and M1.6 cancelled edge) | **32 passed, 52 deselected** |
| Explicit migration-focused | **2 passed, 82 deselected** |
| Delegation and job suites | **149 passed** |
| Full backend suite | **236 passed** |
| Desktop suite | **18 passed across 3 files** |
| TypeScript and production build | **Passed**, 1,590 modules transformed |
| `git diff --check` | **Passed** |

Test commands used `python -m pytest -p no:cacheprovider` with isolated `.pytest-m1-12-*` base directories. Desktop used `npm.cmd test -- --run`; TypeScript/build used `npm.cmd run build`. A first targeted replay/migration invocation from repository root used a backend-relative test path and failed to locate the test file; rerunning from `backend/` passed. Desktop tooling required the already-used authorized environment because sandboxed esbuild could not traverse to the Vite config.

## 7. Remaining limitations and approved scope

- M1 is admission-only. Child worker claiming/execution, parent resumption, public admission API, parallel inference, and M2 are unavailable.
- Valid running-child phase checks are defensive persisted-lineage validation and fixture-level tests; no production path creates those child states today.
- The historical pre-M1 fixture is untracked locally, so test reproducibility on a clean checkout depends on separately preserving/tracking it.
- SQLite assumptions remain within the documented single-process deployment, and the additive self-FK limitation remains protected by runtime lineage validation.
- This review establishes no production-readiness claim and no exactly-once external side-effect guarantee.

**Scope assessed:** internal, transactional, owner-scoped child admission and idempotent validation only, with child records non-dispatchable and parents remaining yielded. This report does not authorize M2. A new read-only independent review is required against a frozen worktree before M1 can receive final approval.

**Verdict:** BLOCK — the read-only review boundary was violated, and the current report is not an independent final verification. The untracked historical fixture and documented additive self-FK limitation are additional residual constraints.
