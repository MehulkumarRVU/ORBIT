# P2.2.4.6 M1.6 — Independent Verification

**Date:** 2026-12-31
**Repository / branch:** `MehulkumarRVU/ORBIT` / `main`
**HEAD:** `eb6d089dcc8a167f0fb0cee8d1fbdd9954c6adc2`
**Review scope:** M1.5 child-batch integrity, its additive manifest migration, prior M1/M1.1 protections, and feature isolation.

## Verdict

**BLOCK** — one Medium correctness finding remains. The request hash, ordered identity manifest, task/execution/job links, and parent/checkpoint lineage are independently verified. However, the shared validator does not verify `AgentDelegation.status` on the idempotent replay path. With the parent still yielded, a persisted edge changed to `cancelled` is returned as a successful replay. Nested admission separately checks the edge status, but the replay branch returns before that check. Reject inconsistent edge lifecycle state before M1.5 can be considered fully verified.

## Worktree and method

The worktree was already dirty before this review, with earlier P2.2/M1 source, documentation, fixture, and test changes plus untracked scratch directories. Those files were preserved. This report is the only intentional tracked-scope addition from this review. A disposable probe database was created under `backend/.pytest-m1-6-probe/` and left in place; no user database was opened. No source, schema, test, dependency, README, TECH, or project-status file was edited during the review.

Reviewed the four requested documents, actual admission/validator and migration code, ORM models, tests, worker/job/API/security paths, and earlier M1.3/M1.4 evidence. The migration tests and additional probes used disposable SQLite databases. The desktop test/build ran in the authorized environment after the sandboxed Vite/esbuild process could not read the config through its parent directory.

## Finding M1.6-01 — replay accepts an invalid delegation-edge status

**Severity:** Medium
**Files:** `backend/app/agents/delegation.py:123-335,337-425,474-495`; `backend/tests/test_delegation_admission.py:744-840`.

`_validate_persisted_batch()` checks request status, count/order, manifest, lineage fields, child records, registry fingerprints, permissions, privacy, and request hash. Its per-edge predicate does not check `edge.status` (`delegation.py:264-335`). The replay branch invokes the shared validator and returns immediately (`delegation.py:474-495`). `_assert_persisted_parent_lineage()` does check that an incoming edge is `admitted` or `running` (`delegation.py:403`), but replay does not call that nested-only function. The M1.5 replay corruption parameterization covers many edge fields but no edge status (`test_delegation_admission.py:744-840`).

### Reproduction

Using the production `admit_children()` service with a disposable SQLite database:

1. Create and admit a valid one-child root batch.
2. Directly set that batch’s `AgentDelegation.status` to `cancelled`, leaving the root execution, task, job, and yield checkpoint in `waiting_children`.
3. Replay the same idempotency key and canonical child request.

**Observed:** `REPLAY_ACCEPTED True edge_status=cancelled children=1`. The probe did not create records or charge quota on replay, but it returned a result describing a batch whose edge state is inconsistent with a normal admitted/running replay. This is a persisted-state consistency gap, not a public execution route. The service should validate the allowed lifecycle state for every edge in the shared validator and test invalid/cancelled edge status on replay. If terminal edge states are intended to replay, the result must explicitly reflect that state and the parent/child state relationship must be validated.

## Batch integrity checks independently verified

### Hash, ordering, and identity manifest

- `_request_hash()` canonicalizes the ordered `agent_id`, `version`, and NFC/trim-normalized objective payload using sorted-key compact JSON and SHA-256 (`delegation.py:87-94`). New admission computes IDs before persisting the request and stores an ordinal list of delegation/task/job/execution IDs in `child_manifest_json` (`delegation.py:639-661`).
- The validator requires exactly `child_count` edges and contiguous ordinals, then compares every edge/task/job/execution ID to the immutable manifest (`delegation.py:212-237`). It reconstructs the canonical request hash from persisted edge agent/version and task objective data (`delegation.py:326-335`). Replay also compares the incoming digest to the immutable stored digest (`delegation.py:474-485`).
- Per-edge checks bind owner, request, parent/root/task/step/checkpoint/depth, registered child version/fingerprint, child task/execution/job relationships, the delegated job type/resource/idempotency key/input, and the task’s `last_execution_id` (`delegation.py:264-335`). Registry and permission/privacy ceilings are checked in that same path.
- Normal ORM mutation of `child_manifest_json` was rejected by the request immutability trigger. In a separate disposable probe, I dropped that trigger and changed the manifest to `[]`; replay raised `DelegationAdmissionError` (“Persisted delegation child identities do not match the immutable manifest”), and a before/after snapshot of tasks, executions, requests, edges, checkpoints, jobs, and quota was identical.
- The M1.5 tests cover changed objectives, missing/extra edges, duplicate child agent identity, reordered ordinals, identity drift, owner/root/depth/checkpoint/request-step drift, wrong definition version, and widened provider/category/context values (`test_delegation_admission.py:718-840`). A fresh admitted batch’s manifest was independently compared to all returned IDs and matched.

### Parent, checkpoint, and nested lineage

The shared validator resolves parent execution/task/job under the request owner; validates the parent pinned definition and root; requires a waiting parent plus the exact `waiting_child` checkpoint bound to request ID, owner, task, job, execution, version, and ownership/reservation generations (`delegation.py:157-211`). Nested admission finds exactly one incoming edge by child execution without owner filtering and invokes the shared batch validator before its additional incoming-edge/ancestor checks (`delegation.py:337-425`). These checks run under the transaction described below.

Direct internal misuse is constrained by server-derived execution/task identity, a live task reservation and job fence, registry fingerprint checks, SecurityAuthority, Emergency Stop, and the explicit parent definition policy (`delegation.py:497-584`). No API route calls `admit_children()`; the internal service is not exposed to untrusted request data.

## Idempotent replay and transaction safety

`admit_children()` starts `BEGIN IMMEDIATE` before it looks up a prior idempotency record (`delegation.py:468-477`). Replay validates the original request, expected parent IDs, checkpoint version, complete edge set, manifest, and canonical hash before returning. The valid concurrent replay test serializes callers and observes the original complete result without changing the protected-state snapshot or quota (`test_delegation_admission.py:842-862`). The injected edge-insert failure test confirms the surrounding rollback restores the entire admission transaction (`test_delegation_admission.py:865-881`).

I independently confirmed that missing manifest entries are rejected by the validator and that a direct tampered-manifest replay does not modify protected state. The status finding above is the exception: status is omitted from the shared replay validator, although nested incoming-edge validation rejects a status outside `admitted`/`running`.

## Migration safety

- Fresh initialization creates the nullable `child_manifest_json` ORM column from `AgentDelegationRequest` (`backend/app/models/entities.py:219-254`). The SQLite startup path detects an existing request table without that column and adds it using `ALTER TABLE` (`backend/app/core/database.py:261-271`).
- Existing M1 rows receive NULL, are not rewritten, and fail closed because the validator’s expected manifest cannot equal NULL (`delegation.py:223-237`). The request table’s no-update/no-delete triggers are installed by `init_db()` (`database.py:327-339`), protecting new manifests after insertion.
- The M1-upgrade regression starts from a populated disposable DB, removes the new column to represent the previous M1 table shape, runs the real current `init_db()` twice, verifies the restored column and preserved NULL legacy request, then verifies replay rejection with unchanged protected state (`test_delegation_admission.py:883-914`).
- The focused run also exercised the representative pre-M1 fixture migration and M1.3 preservation/idempotence tests. The fixture provenance and SQLite self-FK limitation remain as documented in the M1.3 report. No production database was used.

## Previous protections and feature isolation

- **Synchronous task lineage:** orchestrator rejects delegated tasks before execution mutation (`backend/app/agents/orchestrator.py:284-299`); ordinary enqueue checks inside `BEGIN IMMEDIATE` (`backend/app/jobs/service.py:124-140`); atomic task reservation has an owner-scoped `NOT EXISTS` delegated-edge predicate (`backend/app/agents/task_reservation.py:72-93`).
- **Queue capacity:** ordinary and child admissions share owner-scoped pending counts for `queued`, `running`, and `retry_wait`; child admission uses the canonical `job_max_pending` setting and `BEGIN IMMEDIATE` (`backend/app/jobs/service.py:44-54,129-172`; `backend/app/agents/delegation.py:606-609`). Existing concurrent capacity tests passed.
- **Emergency Stop and owner scope:** new admission checks global active control state and `SecurityAuthority` before parent-fence checks (`delegation.py:497-516`). Owner IDs scope parent/request/child references. Emergency Stop terminalizes waiting parents and admitted children (`backend/app/security/emergency_stop.py:79-135`); subsequent replay then fails the required waiting-parent/checkpoint check. The replay does not perform new tool or quota side effects.
- **Checkpoint/fencing and privacy:** new admission validates current claim/checkpoint generations and safe phase; child/provider/category/privacy context ceilings are checked by the persisted-batch validator and original admission logic.
- **Still unavailable:** no public delegation endpoint exists, `admit_children()` has no API caller, worker selection/claim excludes `delegated_agent_task_execution` (`backend/app/jobs/worker.py:32,601-626`), no child handler dispatches tools, and the job-state graph does not permit a waiting parent to requeue (`backend/app/jobs/service.py:25-34`). No parent resumption or parallel inference was introduced.

## Test execution

| Command/check | Result |
|---|---:|
| `python -m pytest -p no:cacheprovider -q --basetemp .pytest-m1-6-focused tests/test_delegation_admission.py -k "persisted_batch_hash or idempotent_replay_rejects or valid_concurrent_replay or integrity_failure or legacy_m1_request_without_identity_manifest or nested_parent_lineage or nested_admission_rejects or pre_m1_historical_schema"` | **31 passed, 16 deselected** |
| `python -m pytest -p no:cacheprovider -q --basetemp .pytest-m1-6-focused tests/test_delegation_admission.py tests/test_jobs.py` | **112 passed** |
| `python -m pytest -p no:cacheprovider -q --basetemp .pytest-m1-6-full` | **199 passed** |
| `npm.cmd test -- --run` in `apps/desktop` | **18 passed across 3 files** |
| `npx.cmd tsc --noEmit` in `apps/desktop` | **passed** |
| `npm.cmd run build` in `apps/desktop` | **passed**, 1,590 modules transformed |
| `git diff --check` | **passed** |

The full backend suite includes fresh initialization, representative pre-M1 migration, repeated initialization, and M1-without-manifest migration tests. Additional manifest mutation and invalid-edge-status reproductions used disposable SQLite DBs. No live provider/tool side effect was used.

## Remaining risks

- The Medium edge-status replay gap is unresolved and blocks approval. Add allowed edge lifecycle checks and regressions for cancelled/unknown status and child job/task/execution lifecycle inconsistency.
- Existing pre-M1.5 requests without a manifest cannot be replayed or used for nested lineage; they fail closed and require separate operator/data disposition if such records exist.
- The additive `root_execution_id` migration still lacks a self-FK on upgraded SQLite tables; runtime lineage checks remain mandatory.
- Verification covers the documented single-process SQLite deployment, not multiple backend processes or exactly-once external effects.
- Delegation remains disabled and M2 was not started.

No fixes were made during this review. Existing user changes and untracked files were preserved; nothing was staged, committed, pushed, reset, cleaned, or discarded.

## Final recommendation

**BLOCK** — the M1.5 validator’s replay path accepts an invalid persisted edge lifecycle state. The finding is bounded by feature isolation but is a reproducible correctness gap in the reviewed contract.
