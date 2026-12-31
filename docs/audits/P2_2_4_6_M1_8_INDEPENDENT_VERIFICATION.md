# P2.2.4.6 M1.8 — Independent Lifecycle Verification

**Repository / branch:** `MehulkumarRVU/ORBIT` / `main`
**HEAD inspected:** `eb6d089dcc8a167f0fb0cee8d1fbdd9954c6adc2`
**Verdict:** **BLOCK** — the original cancelled-edge replay is fixed, but a Medium lifecycle-integrity gap remains in the queued-child predicate.

## Worktree and review method

The shared worktree was already dirty, with pre-existing M1/P2.2 changes, untracked source/tests/reports, and pytest scratch data. Those files were preserved. Only this report and the M1.8 entry in `docs/development/PROJECT_STATUS.md` were intentionally edited; no application code, schema, test, dependency, or migration was modified. The new `.pytest-m1-8-full/` test directory is left in place. No changes were staged, committed, pushed, reset, cleaned, or discarded.

I read the M1.7 report, M1.6 verification, M1.5 remediation, current status, actual source and tests. I ran the production `admit_children()` service against disposable SQLite databases, including a separate temporary database probe for altered ownership-generation metadata. No real database or external action was used.

## Finding M1.8-01 — queued lifecycle accepts changed ownership generations

**Severity:** Medium
**Status:** Confirmed; blocks approval of the lifecycle-integrity contract.

Admission creates a child job with `attempt_count=0` and an admitted child execution with `ownership_generation=0` (`backend/app/agents/delegation.py:719-729`). The queued branch of `_valid_child_lifecycle()` checks edge/task/execution/job statuses, task token, worker token, lease, retry, cancellation, and completion fields (`delegation.py:132-143`), but does not require the task reservation generation, job ownership generation, execution ownership generation, job attempt count, or started timestamp to remain consistent with that initial queued state.

### Reproduction

Using a disposable SQLite file and the production service path:

1. Create a normal running root parent and call `admit_children()` for a one-child batch.
2. Leave the child task `planned`, child execution `admitted`, and child job `queued` with no worker or lease.
3. Mutate the persisted child execution and child job `ownership_generation` from their admission value `0` to `5`.
4. Replay the original key and canonical request through `admit_children()`.

**Observed:** `queued_generation_tamper_replay=True child_ids_returned=1`.

This state cannot result from the current M1 child lifecycle: child admission writes generation zero, and the worker explicitly excludes `delegated_agent_task_execution` jobs (`backend/app/jobs/worker.py:601-626`). The validator therefore returns identifiers for a persisted batch whose queued child execution/job generation has drifted from its admission identity. No tool can execute from this result under current feature isolation, so this is not evidence of a tool-dispatch bypass. It is nevertheless inconsistent with the stated fail-closed lifecycle rule and should be closed before approving M1 lifecycle integrity. Suggested remediation is to bind the queued branch to the exact unclaimed initial generation/attempt metadata and add corruption regressions for mismatched/nonzero generations and prior-attempt markers.

## Original M1.6 reproduction — independently verified fixed

I independently ran the exact cancelled-edge parameter case against disposable SQLite. It first persists a valid batch, changes one edge to `cancelled` while the parent remains yielded, then invokes the same idempotent replay. **Result: 1 passed, 57 deselected.** The test requires `DelegationAdmissionError` and compares protected-state snapshots taken after corruption and after rejection. No replay result or child IDs are returned and replay does not repair the edge or change quota.

The lifecycle call path is shared: `admit_children()` begins `BEGIN IMMEDIATE`, finds the existing request, then calls `_validate_persisted_batch()` before returning (`delegation.py:509-539`). The shared per-edge predicate is part of that batch validator (`delegation.py:123-165, 326-371`). Nested admission calls the same batch validator while proving its incoming edge (`delegation.py:383-415`) before admitting any new descendants. No separate nested-only status rule remains.

## Lifecycle state matrix

| Edge status | Child task / execution / job state | Validator outcome | State-machine evidence |
|---|---|---|---|
| `admitted` | `planned` / `admitted` / `queued`; no worker/lease/retry/cancellation/completion metadata | Accepted, subject to M1.8-01 generation/attempt gap above | Created by child admission (`delegation.py:719-729`). |
| `admitted` | `running` / `running` / `running`; non-null tokens, live leases, matching job/execution generation, task lease not beyond job lease, no cancellation request | Accepted | Preserved for coherent nested-parent lineage. Current M1 worker cannot produce it because child jobs are excluded from claims. |
| `cancelled` | Any | Rejected | Owner cancellation changes the edge and terminalizes yielded parent/admitted child (`backend/app/jobs/service.py:265-315`); Emergency Stop does likewise (`backend/app/security/emergency_stop.py:75-127`). |
| `failed`, `expired`, `running`, unknown | Any | Rejected | No current source transition sets these edge values. `running` applies only to child records, not the edge. |
| `admitted` | retry-wait, cancellation requested, expired lease, mixed or mismatched task/execution/job states | Rejected by status/liveness checks | Regression cases exercise these combinations in `backend/tests/test_delegation_admission.py:744-890`. |

For all accepted cases, the shared batch validator additionally requires a waiting parent execution/task/job, its exact `waiting_child` checkpoint and matching owner/root/request/checkpoint generation provenance (`delegation.py:201-260`).

## Other integrity and security results

- **Batch identity:** The validator requires the expected edge count and ordered ordinals, exact immutable child identity manifest, owner-scoped child task/execution/job records, parent/root/depth/task/job/request/checkpoint linkage, pinned registry fingerprints, canonical request hash, permission and privacy ceilings, and context denial (`delegation.py:262-379`). The M1.5 tests include missing/additional/reordered/mismatched records and altered permissions/privacy.
- **Replay atomicity and quota:** Replay occurs after `BEGIN IMMEDIATE`, is read-only, and does not charge quota. Valid concurrent replay coverage verifies identical original results and unchanged protected snapshots (`test_delegation_admission.py:893-914`). Invalid status tests also assert state preservation. The preserved snapshot models tasks, executions, request/edge rows, checkpoints, jobs, and `DailyPolicyLimit` (`test_delegation_admission.py:391-405`).
- **Nested admission:** Valid nested-parent admission passes; malformed/missing/cross-owner/wrong-root/wrong-depth/status/checkpoint edges reject without mutating the running parent or quota (`test_delegation_admission.py:627-713`).
- **Earlier protections:** Ordinary synchronous orchestration rejects delegated tasks before execution mutation (`backend/app/agents/orchestrator.py:284-299`); ordinary enqueue rejects them inside its serialized transaction (`backend/app/jobs/service.py:120-145`); task reservation includes an owner-scoped delegated-edge exclusion (`backend/app/agents/task_reservation.py:72-93`). Queue admission uses `get_settings().job_max_pending` and the shared owner pending states (`delegation.py:650-654`; `backend/app/jobs/service.py:37-54`), with configured-boundary/concurrency regressions at `test_delegation_admission.py:510-593`.
- **Emergency Stop / ownership:** New admission checks active system control and SecurityAuthority (`delegation.py:541-550`); parent and child records are owner-scoped throughout validation. Emergency Stop terminalizes admitted edges. The exact cancelled-edge replay test confirms this lifecycle cannot return children while the parent remains yielded.
- **Migration:** No migration was changed. The full backend run includes additive M1 manifest migration and historical pre-M1 migration regressions (`test_delegation_admission.py:934-1000`). Existing NULL legacy manifests fail closed. The documented absence of an additive `root_execution_id` self-FK on upgraded SQLite schemas remains a runtime-validation limitation.
- **Feature isolation:** `admit_children()` has no caller under `backend/app` outside its own definition; no public admission API was added. Worker claim candidate and claim CAS both exclude delegated child job type (`worker.py:601-626`). No child execution handler or parent-resumption path was found. No parallel inference was added.

## Verification results

| Check | Result |
|---|---:|
| Focused lifecycle/integrity/lineage tests (`test_delegation_admission.py -k "idempotent_replay_rejects_corrupt_batch or nested_admission_rejects_invalid_persisted_parent_edge or valid_nested_parent_lineage or valid_concurrent_replay"`) | **38 passed, 20 deselected** |
| Exact cancelled-edge replay reproduction | **1 passed, 57 deselected** |
| Delegation and job suites (`python -m pytest -p no:cacheprovider --basetemp=.pytest-m1-8-delegation-jobs -q tests/test_delegation_admission.py tests/test_jobs.py`) | **123 passed** |
| Full backend (`python -m pytest -p no:cacheprovider --basetemp=.pytest-m1-8-full -q`) | **210 passed** |
| Desktop (`npm.cmd test -- --run`) | **18 passed across 3 files** |
| TypeScript and production build (`npm.cmd run build`, executes `tsc && vite build`) | **Passed**, 1,590 modules transformed |
| `git diff --check` | **Passed**; the new untracked report and existing untracked M1 source/test files were also checked for trailing whitespace. |

## Residual risks and recommendation

The confirmed generation/attempt gap is bounded by feature isolation: child jobs cannot be claimed, and the probe produced no external effect. It still means the shared validator can report success for a queued record inconsistent with the actual admission state. The M1.7 report's broad queued-lifecycle claim is therefore stronger than the implementation currently proves.

**BLOCK** — M1.6's cancelled-edge replay is fixed and the prior M1 protections remain present, but M1 lifecycle integrity is not complete until queued ownership-generation and attempt-state validation is enforced and independently tested. No fixes were made, and M2 was not started.
