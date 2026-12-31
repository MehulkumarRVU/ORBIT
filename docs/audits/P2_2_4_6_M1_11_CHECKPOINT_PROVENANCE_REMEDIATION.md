# P2.2.4.6 M1.11 — Running Checkpoint Provenance Remediation

## Result

Running child lifecycle validation now requires the exact latest append-only checkpoint for the persisted child execution. The checkpoint must match owner, child task/job/execution IDs, current version, job/execution ownership generation, task reservation generation, task-step digest, cursor shape, and a supported live phase. Both nested admission and idempotent replay use this check through `_validate_persisted_batch()` inside the existing `BEGIN IMMEDIATE` transaction.

The M1.10 reproduction now fails closed without returning child IDs. There is no supported intermediate state in which a running execution can exist without a checkpoint: `start_or_resume_background_execution()` updates the logical execution and appends its initial/current checkpoint in one `BEGIN IMMEDIATE` transaction, commits, then returns to the orchestrator. A failed transaction rolls back and marks ownership uncertain before dispatch.

No schema migration or dependency was added. Delegated jobs remain excluded from worker claims; this milestone does not implement child execution, a public admission API, or parent resumption.

## Running-state contract from the durable execution implementation

`AgentExecutionCheckpoint` is append-only and versioned. SQLite creates update/delete rejection triggers, and `(execution_id, version)` has a unique index (`backend/app/core/database.py:199-206`; `backend/app/models/entities.py:186-216`). `start_or_resume_background_execution()` performs a live job/task ownership check, creates or updates the logical execution, appends a versioned checkpoint carrying both ownership generations and the task-step digest, sets `execution.checkpoint_version`, and commits those changes in one immediate transaction (`backend/app/agents/checkpoints.py:30-68,71-200`). Orchestration proceeds after that operation returns.

For a running child, the accepted latest checkpoint phases are:

| Phase | Why it can coexist with a running execution | Checkpoint shape |
|---|---|---|
| `ready` | Initial execution checkpoint is committed before the first step begins | `active_step_id` is null; cursor is within the persisted steps list |
| `attempt_started` | A resumed worker has committed its attempt boundary before continuing | `active_step_id` is null; cursor is within the persisted steps list |
| `dispatching` | The current worker has durably recorded the tool-dispatch boundary and may still be running that step | Active step ID matches the step at `next_step_index`; cursor is within the list |
| `step_completed` | A step result and next-step cursor have been committed while the overall task remains active | `active_step_id` is null; cursor is within the persisted steps list |

`terminal` is appended together with terminal execution/task status and completion time. `waiting_child` is appended with the parent transition to `waiting_children` and release of its job/task leases. Neither is a valid running-child phase. A running-without-checkpoint transitional state is not supported because execution initialization/resume and first checkpoint commit atomically before orchestration dispatch. Existing recovery also rejects an uncertain `dispatching` checkpoint for a *new worker resume*; a currently live worker may still legitimately have `dispatching` as its latest checkpoint.

Checkpoint rows do not duplicate root or parent execution IDs. Those identities are proven by the child `AgentExecution` and persisted `AgentDelegation` edge; the checkpoint must point to that exact child execution and its matching owner/task/job. The existing parent-yield checkpoint is independently bound to the parent execution, request, owner, task/job, and generations.

For a valid running child record, the invariant is:

- Edge is still `admitted`; child task, execution, and job are all `running`.
- Task reservation owner equals edge owner, task token and job worker token are non-empty, both leases are live, and task lease does not exceed job lease.
- Job and execution ownership generations are equal and positive. Task reservation generation is a distinct positive counter.
- Exactly one checkpoint exists at `AgentExecution.checkpoint_version`, and this version is the latest checkpoint for that execution.
- Checkpoint owner/task/job/execution links match the current child records; checkpoint ownership generation equals job and execution generations; checkpoint reservation generation equals the task reservation generation.
- Phase, cursor, active-step marker, and task-step digest are valid for the persisted task state.

## Implementation details

- `_valid_child_lifecycle()` now receives the checkpoint that the batch validator resolved and refuses the running branch unless checkpoint provenance and phase/cursor checks pass (`backend/app/agents/delegation.py:124-228`).
- `_validate_persisted_batch()` loads the latest two checkpoint candidates by execution ID and counts rows at the execution's current version. It supplies a checkpoint only when the latest version equals the execution pointer and exactly one row exists at that version (`delegation.py:389-408`). Missing, stale, duplicated, wrong-owner, wrong-job/task/execution, generation-mismatched, bad-digest, and unsafe-phase rows therefore fail the common lifecycle predicate.
- Root and parent linkage remain validated against the immutable edge and child execution, rather than caller-supplied checkpoint IDs (`delegation.py:334-423,435-520`). Replay and nested admission both call the same batch validator while the immediate transaction is held (`delegation.py:231-287,561-591`). No checkpoint is created or repaired by validation.
- A child execution's current checkpoint is append-only; tests that simulate persisted-record corruption drop the append-only guards only in a disposable database. The duplicate-version test also removes the unique version index only in that disposable database to verify validation fails closed even if that invariant has been damaged.

## Regression coverage

Disposable SQLite tests cover:

- The M1.10 running child with matching positive job/execution generations and live leases but no checkpoint: replay rejects and protected-state snapshot remains unchanged.
- Wrong checkpoint execution, job, task, or owner linkage.
- Checkpoint ownership-generation and reservation-generation mismatch.
- Stale checkpoint version, invalid `waiting_child` phase on a running child, malformed task-step digest, and duplicated current checkpoint version.
- Valid live checkpoint phases `ready`, `attempt_started`, `dispatching`, and `step_completed`.
- Nested admission rejection when a running parent has no current checkpoint; valid nested lineage with a complete checkpoint remains covered by the existing nested-parent fixture.
- Valid queued replay, concurrent replay and no duplicate quota charge, plus earlier generation, lifecycle, manifest, migration, owner, queue-capacity, Emergency Stop, and synchronous child-task regressions.

The protected-state snapshot includes AgentTask, AgentExecution, delegation request/edge, checkpoint, BackgroundJob, BackgroundJobEvent, and DailyPolicyLimit rows (`backend/tests/test_delegation_admission.py:436-448`).

## Verification

| Check | Result |
|---|---:|
| Focused checkpoint provenance (`python -m pytest -p no:cacheprovider --basetemp=.pytest-m1-11-final-checkpoint -q tests/test_delegation_admission.py -k "running_child_replay or nested_admission_rejects_running_parent_without_checkpoint"`) | **16 passed, 68 deselected** |
| Generation-focused (`python -m pytest -p no:cacheprovider --basetemp=.pytest-m1-11-final-generation -q tests/test_delegation_admission.py -k "generation or valid_nested_parent_lineage or legacy_identity_manifest"`) | **13 passed, 71 deselected** |
| Lifecycle/replay/lineage/migration-focused (`python -m pytest -p no:cacheprovider --basetemp=.pytest-m1-11-final-lifecycle -q tests/test_delegation_admission.py -k "generation or idempotent_replay_rejects_corrupt_batch or nested_admission_rejects_invalid_persisted_parent_edge or valid_nested_parent_lineage or valid_concurrent_replay or legacy_m1_request_without_identity_manifest or pre_m1_historical_schema or running_child_replay or nested_admission_rejects_running_parent_without_checkpoint"`) | **66 passed, 18 deselected** |
| Delegation and job suites (`python -m pytest -p no:cacheprovider --basetemp=.pytest-m1-11-final-delegation-jobs -q tests/test_delegation_admission.py tests/test_jobs.py`) | **149 passed** |
| Full backend (`python -m pytest -p no:cacheprovider --basetemp=.pytest-m1-11-final-full -q`) | **236 passed** |
| Desktop (`npm.cmd test -- --run`) | **18 passed across 3 files** |
| TypeScript and production frontend build (`npm.cmd run build`) | **Passed**, 1,590 modules transformed |
| `git diff --check` | **Passed after final documentation edits** |

The nested missing-checkpoint case can be rejected at the parent's own current-checkpoint precondition with `ExecutionFenceLost` before the shared incoming-edge validator runs. That is fail-closed and leaves state unchanged. The replay corruption matrix directly exercises the shared child-lifecycle validator and requires `DelegationAdmissionError` with no replay result.

## Files and limitations

- `backend/app/agents/delegation.py` — exact latest child checkpoint resolution and validation in the shared lifecycle path.
- `backend/tests/test_delegation_admission.py` — running-state provenance corruption, supported phase, nested rejection, and append-only tamper tests.
- `README.md`, `TECH.md`, `docs/development/PROJECT_STATUS.md` — precise running-checkpoint contract and milestone status.
- This report.

No source path claims or enables delegated child execution. Since the worker excludes child job type, valid running child cases are fixture-level contract tests for persisted nested lineage, not an assertion that child execution is available. The existing single-process SQLite deployment scope and additive `root_execution_id` self-FK limitation remain. No M2 work, staging, commit, or push occurred.
