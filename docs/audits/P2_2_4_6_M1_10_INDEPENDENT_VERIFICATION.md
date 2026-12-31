# P2.2.4.6 M1.10 — Independent Generation Integrity Verification

**Repository / branch:** `MehulkumarRVU/ORBIT` / `main`
**HEAD inspected:** `eb6d089dcc8a167f0fb0cee8d1fbdd9954c6adc2`
**Verdict:** **BLOCK** — queued generation tampering is rejected, but the shared lifecycle validator accepts an unproven running child generation and replay returns its child ID without a corresponding child checkpoint.

## Scope and worktree

Reviewed the M1.9 report, M1.8 independent findings, M1.7 lifecycle contract, current status, actual `delegation.py`, worker claim path, SQLAlchemy models, and tests. The worktree was already dirty with earlier P2.2/M1 work and untracked reports, source, tests, fixtures, and pytest scratch data. Those were preserved. This review adds only this report; it changes no application source, test, schema, dependency, README, or status file. No stage, commit, push, reset, clean, or discard was performed.

Probes and suites used disposable SQLite databases. No production database or external side effect was used.

## Generation provenance observed

Admission writes each new child manifest with `admission_generations = {job: 0, execution: 0, task_reservation: 0}` (`backend/app/agents/delegation.py:48, 736-745`). The three fields are separate counters:

| Lifecycle | Job generation | Execution generation | Task reservation generation | Validator behavior |
|---|---:|---:|---:|---|
| Newly admitted queued child | Exactly pinned `0` | Exactly pinned `0` | Exactly pinned `0` | Accepted only with admitted edge, planned/admitted/queued statuses, no owner/token/lease, no attempt/start/retry/cancellation/completion metadata, and execution checkpoint version `0` (`delegation.py:140-161`). |
| Running child shape | Positive | Positive and equal to job generation | Positive and independent | Accepted if edge is admitted, statuses align, tokens exist, both leases are live, task lease is no later than job lease, attempt/start metadata exists, and execution checkpoint version is positive (`delegation.py:166-191`). **No checkpoint row is loaded or checked for this child.** |
| Completed or failed child | Any | Any | Any | Rejected: the lifecycle predicate accepts only queued or running child records. M1 does not define these child transitions. |
| Cancelled child/edge | Any | Any | Any | Rejected: a successful edge must remain `admitted`; cancellation changes edge and child state (`delegation.py:140-161`; `jobs/service.py` and `security/emergency_stop.py` cancellation paths). |
| Legacy identity-only manifest | Exactly `0` | Exactly `0` | Exactly `0` | Accepted only for an unclaimed queued child; a legacy manifest cannot establish a later generation (`delegation.py:326-332`, then queued predicate). |
| Missing, malformed, extra, or altered pins | — | — | — | Rejected by exact manifest/pin shape and equality checks (`delegation.py:294-332`). |

The worker increments `BackgroundJob.ownership_generation` on claim and excludes `delegated_agent_task_execution` in both candidate selection and claim CAS (`backend/app/jobs/worker.py:601-640`). Thus there is no production M1 child claim path that could establish a running child generation. Parent jobs do use the worker and task-reservation fencing; that does not establish child generation provenance.

## Finding M1.10-01 — running child generation is accepted without checkpoint provenance

**Severity:** Medium
**Status:** Confirmed; blocks M1 approval.

The running branch in `_valid_child_lifecycle()` verifies scalar generation relationships and requires `execution.checkpoint_version > 0` (`delegation.py:166-191`), but `_validate_persisted_batch()` does not load the running child execution's checkpoint or require a checkpoint whose owner, task, job, execution, version, `ownership_generation`, and `reservation_generation` match the child rows. Its only checkpoint lookup is the *parent's* `waiting_child` checkpoint (`delegation.py:264-287`). The child rows then pass the running predicate at `delegation.py:419-421`.

This accepts a generation value that is internally plausible but not durably evidenced by a checkpoint. The persisted M1 manifest pins initial zeros, not a later claimed generation; because child jobs are deliberately unclaimable, M1 cannot rely on a legitimate child worker claim to supply the missing provenance.

### Independent reproduction

Using a fresh disposable SQLite database and the production `admit_children()` path:

1. Admit a valid one-child batch through the service.
2. Mutate the child task, execution, and job into the validator's coherent running shape: task reservation generation `1`; execution and job ownership generation `1`; matching owner/token and live leases; aligned running states; attempt count and start timestamps set; execution `checkpoint_version=1`.
3. Do not insert any `AgentExecutionCheckpoint` for the child.
4. Replay the original idempotency request using the original request body.

**Observed:** `replay_succeeded=True returned_children=1 child_checkpoint_count=0`.

The probe used the repository's test fixture helpers and production service/validator. It made no external call. This is not evidence of a current worker dispatch bypass—the worker exclusion remains effective—but it proves replay returns a child identifier for a running state whose generation provenance cannot be established. The same shared validator is used by nested admission, so this also affects that internal validation path.

## M1.8 queued-generation reproduction

The queued validator now rejects job ownership generation `5`, execution ownership generation `5`, and both changed together because queued records must match their pinned zero values and initial no-claim metadata (`delegation.py:140-161`). It separately rejects task reservation generation drift. The committed disposable-SQLite parameterized replay regression covers `job_generation`, `execution_generation`, `both_generations`, `reservation_generation`, stale negative generation, missing pin, and malformed string pin (`backend/tests/test_delegation_admission.py:820-995`). Each rejected replay compares a protected-state snapshot after corruption and after rejection (`test_delegation_admission.py:391-405,985-995`).

The exact M1.8 scenario is represented by `both_generations`: job and execution are both changed from `0` to `5`; replay raises `DelegationAdmissionError`, returns no child IDs, and the snapshot remains unchanged. Independent job-only and execution-only variants do the same. These cases passed in the generation-focused and full suites.

## Shared validation and transaction review

- Replay starts `BEGIN IMMEDIATE`, finds the prior request, calls `_validate_persisted_batch()`, and constructs an `AdmissionResult` only after validation (`delegation.py:561-591`).
- Nested admission validates incoming persisted lineage through the same batch validator (`delegation.py:435-467`) within the admission transaction.
- Manifest order and child count are checked, exact IDs and generation pins are compared, and request content is reconstructed and hashed (`delegation.py:289-332, 334-431`). Parent yield checkpoint provenance is checked separately (`delegation.py:257-287`).
- Admission writes quota, request, tasks, executions, jobs, edges, checkpoint and parent yield in the same transaction (`delegation.py:733-829`). Existing trigger-injected rollback tests exercise failure after child creation and at parent yield.
- Rejected queued-generation tests assert no child IDs and unchanged task, execution, delegation, checkpoint, job, and quota snapshots. The running-state custom probe demonstrates the remaining validator acceptance; it is not a mutation performed by replay itself.

## Earlier protections rechecked

- **Immutable manifest and request hash:** exact ordered identity manifest and hash are checked by `_validate_persisted_batch()` (`delegation.py:289-332, 334-431`); tests cover altered hash/content, missing/additional/reordered/duplicated identities and mismatched records.
- **Edge lifecycle and lineage:** edge must be `admitted`; parent/root/task/job/request/checkpoint, depth and owner relationships are validated (`delegation.py:140-192, 257-287, 337-423`). Cancelled/failed/expired and inconsistent child states have regression cases.
- **Registry, permissions, privacy:** current immutable registry fingerprints, effective tool categories, provider/privacy ceilings and context denial are compared (`delegation.py:334-415`); associated corruption tests remain in the integrity suite.
- **Synchronous child-task protection:** service/orchestrator/reservation guards remain present in `backend/app/agents/orchestrator.py`, `backend/app/jobs/service.py`, and `backend/app/agents/task_reservation.py`; M1 regression tests verify rejected operations preserve lineage.
- **Queue capacity:** admission uses the canonical configured pending limit under its immediate transaction; configured-boundary and concurrent admission tests remain in `test_delegation_admission.py:511-624`.
- **Emergency Stop and owner scope:** new admission retains active-control and authorization checks; cancellation/Emergency Stop terminalize admitted child records. Owner-scoped queries and the corruption regressions remain.
- **Migration:** M1.9 adds no migration. Historical pre-M1 and legacy M1 manifest tests remain in the focused selection; the documented additive SQLite self-FK limitation remains.
- **Feature isolation:** no application caller of `admit_children()` was found beyond its definition; no public delegation endpoint, child execution handler, worker child claim, or parent resumption was found. Worker claim candidate and CAS both exclude delegated job type (`worker.py:601-640`).

## Verification results

| Check | Result |
|---|---:|
| Generation-focused (`python -m pytest -p no:cacheprovider --basetemp=.pytest-m1-10-generation -q tests/test_delegation_admission.py -k "generation or valid_nested_parent_lineage or legacy_identity_manifest"`) | **11 passed, 57 deselected** |
| Lifecycle/replay/lineage/migration-focused (`python -m pytest -p no:cacheprovider --basetemp=.pytest-m1-10-lifecycle -q tests/test_delegation_admission.py -k "generation or idempotent_replay_rejects_corrupt_batch or nested_admission_rejects_invalid_persisted_parent_edge or valid_nested_parent_lineage or valid_concurrent_replay or legacy_m1_request_without_identity_manifest or pre_m1_historical_schema"`) | **50 passed, 18 deselected** |
| Delegation and job suites (`python -m pytest -p no:cacheprovider --basetemp=.pytest-m1-10-delegation-jobs -q tests/test_delegation_admission.py tests/test_jobs.py`) | **133 passed** |
| Full backend (`python -m pytest -p no:cacheprovider --basetemp=.pytest-m1-10-full -q`) | **220 passed** |
| Desktop (`npm.cmd test -- --run`) | **18 passed across 3 files**; first sandboxed invocation was denied by esbuild filesystem access, rerun outside sandbox passed |
| TypeScript and production build (`npm.cmd run build`) | **Passed**, `tsc` and Vite; 1,590 modules transformed |
| `git diff --check` | **Passed** |

Disposable test directories were used. Build output was the existing desktop build output; no source or dependency files were changed by verification.

## Required remediation and residual risk

Before approval, either:

1. Make running child validation prove the exact persisted execution checkpoint and its owner/task/job/execution/version plus matching job ownership and task reservation generations (and any required claim/audit provenance); or
2. Since M1 has no legitimate child claim path, reject running child records outright until a separately reviewed child execution milestone defines and tests their complete provenance contract.

Nested admission and idempotent replay must continue to share that rule inside `BEGIN IMMEDIATE`. Add a regression that creates the reproduced running shape without a child checkpoint and requires rejection with unchanged state and no returned IDs. Also test a valid running state only if a real authorized production path can create it.

The queued M1.8 finding is independently verified fixed. No current tool dispatch route was found for the running-state gap because delegated jobs remain excluded from worker claiming. That limits immediate impact, but does not satisfy fail-closed generation integrity. **Do not proceed to M2 until this finding is remediated and independently verified.**
