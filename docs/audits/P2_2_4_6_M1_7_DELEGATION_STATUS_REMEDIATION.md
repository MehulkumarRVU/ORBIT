# P2.2.4.6 M1.7 — Delegation Status Integrity Remediation

## Result

The M1.6 replay lifecycle finding is addressed by a single child-batch lifecycle predicate used by both nested admission and idempotent replay. Validation remains inside the existing SQLite `BEGIN IMMEDIATE` transaction. A failed validation raises `DelegationAdmissionError`; no replay result or child identifiers are returned and the validator does not repair persisted state.

Delegation remains disabled. This change adds no public admission route, child-job claim or execution path, parent resumption, schema migration, or dependency.

## Finding and cause

M1.6 reproduced a successful replay after changing a persisted edge to `cancelled` while leaving the parent execution/task/job and its yield checkpoint in `waiting_children`. Replay called `_validate_persisted_batch()` and returned before the nested-only edge-status check, so matching request/manifest/identity fields were treated as sufficient.

The fix moves lifecycle verification into `_valid_child_lifecycle()` and invokes it for each expected persisted edge in `_validate_persisted_batch()` (source: `backend/app/agents/delegation.py:123-169, 350-370`). Replay calls that shared validator after `BEGIN IMMEDIATE` and before constructing/returning its result (`delegation.py:510-539`). Nested admission invokes the same validator while proving the incoming parent edge (`delegation.py:380-405`); there is no separate nested-only edge status rule anymore.

## Lifecycle contract

The source state machine creates each `AgentDelegation` edge with status `admitted`. The only current edge status mutation paths are owner cancellation and Emergency Stop, and both set admitted edges to `cancelled` while terminalizing the waiting parent and admitted child records (`backend/app/jobs/service.py:280-316`, `backend/app/security/emergency_stop.py:79-135`). No current source path transitions an edge to `running`, `failed`, or `expired`. Therefore the edge itself must be `admitted` for successful replay or nested validation. `cancelled`, `failed`, `expired`, unknown, and `running` edge values are rejected.

The child records must be internally coherent with that admitted edge and the parent still has to satisfy the shared validator's existing yielded-parent and exact `waiting_child` checkpoint checks:

| Accepted child record state | Required consistency | Why accepted |
|---|---|---|
| Queued admission | Edge `admitted`; task `planned`; execution `admitted`; job `queued`; no worker or lease; no retry, cancellation request, or completion metadata | This is the state written by atomic M1 admission and is the normal replay state. |
| Running nested execution | Edge remains `admitted`; task, execution, and job all `running`; task owner matches edge owner; reservation and job leases are both live and task lease does not exceed job lease; job generation matches execution generation; no cancellation request | A child can be the server-established parent of a nested admission in the lineage model. The current M1 worker deliberately cannot create this state; it is retained for coherent nested-lineage validation and must not be confused with an edge status transition. |

Retry-wait, cancellation-requested, expired-lease, terminal, mixed, or otherwise mismatched child records fail closed. A future child runner that adds legitimate transitions must update this shared contract with its own tests and review; M1.7 does not infer such transitions.

## Transaction and rejection behavior

`admit_children()` begins the immediate write transaction before looking up a prior request. On replay it verifies the request digest, expected parent/task/job/step/checkpoint identity, then validates the full persisted batch, including every edge's current lifecycle, before constructing the `AdmissionResult`. The nested admission path performs its incoming-edge and ancestor validation under the same service transaction before new rows or quota changes are made.

Validation is read-only. Rejected replay does not recreate an edge, change an edge status, mutate a parent/task/execution/checkpoint, create a job, or charge delegation quota. The protected-state snapshot assertions include tasks, executions, delegation requests/edges, checkpoints, jobs, and policy quota. `BEGIN IMMEDIATE` preserves serialization with concurrent admission/replay. The existing valid concurrent replay test still returns the original complete batch and leaves the snapshot and quota unchanged.

## Regression coverage

Disposable SQLite tests now exercise:

- The exact M1.6 cancelled-edge replay while its parent remains yielded.
- Failed, expired, unsupported-running, missing, and mixed-status edge sets.
- Nested admission status parity, including valid nested parent lineage.
- Child job `retry_wait`, a queued child with cancellation requested, and an expired running child lease.
- Valid complete replay and concurrent valid replay with no duplicate quota charge.
- Protected-state equality after rejected replay/nested admission.

The relevant parameterized tests are in `backend/tests/test_delegation_admission.py:657-713,744-890`; successful nested and concurrent replay coverage is at `:627-655,893-914`.

## Verification

| Check | Result |
|---|---:|
| Focused lifecycle, replay, and nested-lineage selection (`test_delegation_admission.py -k "idempotent_replay_rejects_corrupt_batch or nested_admission_rejects_invalid_persisted_parent_edge or valid_nested_parent_lineage or valid_concurrent_replay"`) | **38 passed, 20 deselected** |
| Focused replay/lineage/migration selection (`python -m pytest -p no:cacheprovider --basetemp=.pytest-m1-7-migration-focused -q tests/test_delegation_admission.py -k "pre_m1_historical_schema or legacy_m1_request_without_identity_manifest or nested_admission_rejects_invalid_persisted_parent_edge or idempotent_replay_rejects_corrupt_batch"`) | **38 passed, 20 deselected** |
| Full backend suite (`python -m pytest -p no:cacheprovider --basetemp=.pytest-m1-7-full-final -q`) | **210 passed** |
| Delegation and job suites (`python -m pytest -p no:cacheprovider --basetemp=.pytest-m1-7-delegation-jobs -q tests/test_delegation_admission.py tests/test_jobs.py`) | **123 passed** |
| Desktop (`npm.cmd test -- --run`) | **18 passed across 3 files** |
| TypeScript check and production frontend build (`npm.cmd run build`, runs `tsc && vite build`) | **Passed**, 1,590 modules transformed |
| `git diff --check` | Passed for tracked diff; new untracked report checked separately. |

The first full backend run exposed two test-only problems: the queued lifecycle predicate did not yet reject cancellation-request metadata, and a test fixture tried an illegal `queued -> retry_wait` SQLite transition. The predicate was tightened and the fixture now uses the valid `queued -> running -> retry_wait` transition path. The focused rerun and final full suite above passed. No production database or external side effect was used.

## Files and compatibility

- `backend/app/agents/delegation.py` — shared lifecycle contract and shared validator integration.
- `backend/tests/test_delegation_admission.py` — lifecycle corruption and preservation regressions.
- `README.md`, `TECH.md`, and `docs/development/PROJECT_STATUS.md` — lifecycle behavior and current feature boundary.
- This report.

No schema or migration changed. Existing pre-M1 migration behavior and the documented additive SQLite self-FK limitation remain unchanged. Existing single-process SQLite assumptions remain. M1 child execution, worker claiming, parent resumption, public APIs, and parallel inference remain unavailable. This report does not approve M2.
