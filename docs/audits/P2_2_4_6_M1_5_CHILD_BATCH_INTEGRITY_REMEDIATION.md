# P2.2.4.6 M1.5 — Child-Batch Integrity Remediation

**Date:** 2026-12-31
**Branch / inspected baseline:** `main` / `eb6d089dcc8a167f0fb0cee8d1fbdd9954c6adc2`
**Scope:** M1.4 request-hash and idempotent-replay integrity findings only. No child execution, worker claiming, public admission API, or parent resumption was added.

## Result

Both M1.4 findings were addressed in the internal admission service. Nested admission and idempotent replay now validate the persisted request and complete child batch under the existing SQLite `BEGIN IMMEDIATE` transaction. A matching caller hash alone is insufficient. New requests persist an immutable ordered identity manifest because the content hash alone cannot distinguish replacement child IDs with identical content. The validator rejects inconsistent persisted state without repairing it or mutating quota, parent, checkpoint, task, execution, job, request, or edge state.

Delegation remains disabled as an end-to-end feature. The worker still excludes delegated child jobs, there is no public admission endpoint, and no parent-resume path exists.

## Implementation

### Shared persisted-batch validator

`backend/app/agents/delegation.py:123-319` adds `_validate_persisted_batch()`. It is used by both the replay branch (`delegation.py:458-477`) and nested-parent provenance validation (`delegation.py:321-371`). Both call sites are reached after `_begin_immediate()` in `admit_children()` (`delegation.py:440-443`), so the validation and any competing SQLite admission are serialized.

The validator checks:

- Request status, bounded child count, SHA-256 format, optional incoming content hash, and caller-derived owner/parent/task/job/step/checkpoint identity.
- Parent execution, task, and job references; the pinned parent definition/fingerprint; root identity; waiting state; and the exact `waiting_child` checkpoint with matching request ID, owner, task, job, execution, and generations.
- Exactly `child_count` edges with ordinals equal to `0..child_count-1`, in order. Missing, extra, or gapped rows fail closed.
- Exact delegation-edge, task, job, and execution IDs against the request immutable ordered manifest. Replacing an edge or child identity with a new but otherwise valid row is rejected.
- For every edge, owner and request linkage; parent/root/task/step/checkpoint/depth; child definition/version/fingerprint; child task, execution, and job identities; job type/resource/idempotency key/input; and the task’s execution pointer.
- Child definitions against the pinned registry. Persisted tool-category and provider/privacy ceilings cannot exceed the resolved parent/child definition intersection. Context must remain `none` with no context grant.
- The canonical request hash reconstructed from the ordered persisted edge agent IDs, definition versions, and task objectives. The stored immutable digest must match; replay also requires it to match the incoming canonical request digest.

The validator does not update request or edge history. In particular, a broken replay is rejected rather than reconstructed. Complete valid replay returns the original task/job/execution/edge IDs and does not run quota charging or parent-yield writes.

### Transaction and rollback behavior

`admit_children()` retains the existing `BEGIN IMMEDIATE` boundary. Initial admission validates an incoming nested parent’s complete original batch before quota consumption or new child persistence. Replay validates the persisted request and batch before returning. Any mismatch raises `DelegationAdmissionError`; the surrounding exception path rolls back the transaction.

The admission transaction still creates the quota update, request, children, executions, jobs, edges, yield checkpoint, and parent transitions atomically. An injected edge-insert failure after those earlier writes rolls back the whole transaction.

The additive SQLite migration adds nullable `agent_delegation_requests.child_manifest_json` to databases created by the earlier M1 schema. New requests populate it before child rows are written; existing immutable-request triggers protect it after insertion. Existing request rows receive NULL and are not backfilled: their original generated child IDs cannot be proven from the old request hash. Nested admission and replay of such a row fail closed. The regression starts with a populated disposable M1 database, removes the new column to represent the pre-M1.5 request-table shape, invokes the real current `init_db()` twice, checks the restored column and unchanged NULL legacy record, then verifies replay is rejected without mutation.

## Regression coverage

Added coverage in `backend/tests/test_delegation_admission.py`:

- Changed persisted child objective fails the reconstructed hash check during nested admission, with protected state unchanged (`:718-741`).
- Corrupt replay cases include a changed objective, missing edge, unexpected extra edge, duplicate child agent identity, reordered ordinals, wrong parent, cross-owner edge, wrong root/depth/step/checkpoint, wrong child execution/task identity, registry-version mismatch, widened provider/category permissions, and implicit context (`:744-840`).
- Valid concurrent replays return the complete original batch and leave all protected state, including quota, unchanged (`:842-862`).
- An injected edge insertion failure verifies rollback across tasks, executions, request/edges, checkpoints, jobs, quota, and parent state (`:865-881`).
- An existing M1 request without a manifest migrates idempotently and fails closed without historical identity inference or state changes (`:883-915`).
- `_protected_state_snapshot()` records the persisted rows of those seven model groups for before/after assertions (`:391-402`).

Existing nested-lineage, M1.1 synchronous-child protection, queue capacity/concurrency, Emergency Stop, and historical migration tests remain present and passed. All test databases were disposable SQLite files under pytest’s backend-local temporary directory. No real user database or external side effect was used.

## Verification results

| Command/check | Result |
|---|---:|
| `python -m pytest -p no:cacheprovider -q --basetemp .pytest-m1-5-focused tests/test_delegation_admission.py -k "persisted_batch_hash or idempotent_replay_rejects or valid_concurrent_replay or integrity_failure or legacy_m1_request_without_identity_manifest"` | **21 passed, 26 deselected** |
| `python -m pytest -p no:cacheprovider -q --basetemp .pytest-m1-5-focused tests/test_delegation_admission.py` | **47 passed** |
| `python -m pytest -p no:cacheprovider -q --basetemp .pytest-m1-5-focused tests/test_delegation_admission.py tests/test_jobs.py` | **112 passed** |
| `python -m pytest -p no:cacheprovider -q --basetemp .pytest-m1-5-full` | **199 passed** |
| `npm.cmd test -- --run` in `apps/desktop` | **18 passed across 3 files** |
| `npx.cmd tsc --noEmit` in `apps/desktop` | **passed** |
| `npm.cmd run build` in `apps/desktop` | **passed**, 1,590 modules transformed |
| `git diff --check` | **passed** |

The sandboxed first desktop test/build attempts could not read the Vite configuration through the repository’s parent directory. Both requested commands were rerun in the authorized execution environment and passed. TypeScript checking passed in the sandboxed run. No Code Integrity or execution-policy setting was changed.

## Files changed for M1.5

- `backend/app/agents/delegation.py` — shared persisted batch/request validator and replay/nested-lineage integration.
- `backend/app/models/entities.py` ? nullable persisted child identity manifest field.
- `backend/app/core/database.py` ? idempotent additive migration for the manifest column.
- `backend/tests/test_delegation_admission.py` — corruption, rollback, and concurrent replay regressions.
- `docs/audits/P2_2_4_6_M1_5_CHILD_BATCH_INTEGRITY_REMEDIATION.md` — this report.
- `docs/development/PROJECT_STATUS.md` — M1.5 status and verification results.
- `README.md`, `TECH.md` — current M1 integrity behavior and disabled-feature boundaries.

The worktree already contained earlier uncommitted M1/P2.2 work and untracked fixtures/scratch directories. Those were preserved and not staged, committed, pushed, reset, cleaned, or discarded. One nullable SQLite column was added; no dependency was added.

## Remaining risks and limits

- M1 remains an internal admission foundation, not enabled delegation. Child jobs cannot be claimed or executed, there is no public admission API, and parents cannot resume from children.
- The historical additive SQLite migration still cannot add a `root_execution_id` self-FK to already-existing tables. Runtime lineage checks remain required; see the M1.3 assurance report.
- The validator fails closed if registry history, immutable records, or cross-row provenance is unavailable or inconsistent. Legacy M1 request rows predate the child identity manifest and cannot be replayed or used as nested lineage until separately reviewed; their original child IDs are not inferred. It does not attempt repair or historical reconstruction.
- These automated checks establish behavior for the documented single-process SQLite deployment only. They do not establish multi-process worker safety or exactly-once external effects.

No M2 work was started. No changes were staged, committed, or pushed.
