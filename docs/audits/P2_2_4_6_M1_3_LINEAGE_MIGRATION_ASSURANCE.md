# P2.2.4.6 M1.3 — Lineage and Migration Assurance

**Date:** 2026-12-31  
**Repository / branch:** `MehulkumarRVU/ORBIT` / `main`  
**Baseline inspected:** `eb6d089dcc8a167f0fb0cee8d1fbdd9954c6adc2` (committed P2.2.4.5.2, before M1 additions)  
**Scope:** Nested lineage validation and representative pre-M1 migration assurance only.

## Outcome

Both deferred M1.2 gaps are addressed within M1’s existing admission-only scope:

1. Nested parent admission validates exactly one canonical incoming delegation edge against the persisted parent, child execution, tasks, job, owner, root, depth, idempotency request, and yielded parent checkpoint.
2. An isolated SQLite fixture derived from the actual committed pre-M1 schema exercises the current additive `init_db` migration with representative records and verifies preservation, safe handling of unprovable ancestry, idempotence, FKs, indexes and uniqueness constraints.

No public API, child execution, child-job claiming, parent resumption, parallel inference, or desktop delegation feature was added. The default agent remains delegation-disabled.

## Nested lineage implementation

`backend/app/agents/delegation.py::_assert_persisted_parent_lineage` now runs from inside `admit_children`’s existing `BEGIN IMMEDIATE` transaction, after the current parent task/execution/job fence and current checkpoint have been verified and before quota charging or child writes.

For a root parent, the helper requires `parent.id == root_id`, `root_execution_id == id`, and depth zero. For a nested parent, it:

- Resolves the persisted `parent_execution_id` under the same owner, and requires parent and ancestor to share the requested root and have consecutive depths.
- Queries by `child_execution_id` without first filtering owner. Exactly one row must exist; a missing or ambiguous set fails closed rather than being hidden by owner filtering.
- Cross-checks the canonical edge’s owner, parent/child execution IDs, root, parent/child task IDs, child job, child agent/version/fingerprint, privacy ceiling and depth against the persisted executions.
- Cross-checks the immutable admission request’s owner, parent execution/task/job, parent step, checkpoint version, ordinal range and admitted status against the edge.
- Requires the ancestor execution, task and job to remain in the matching `waiting_children` state, with the task still pointing to the ancestor execution.
- Requires the ancestor’s exact append-only checkpoint to match owner/job/task/execution/version, phase `waiting_child`, request ID, and current job/execution/reservation generations.

These checks use no caller-supplied root or ancestor as authority. The requesting execution identity is already derived from the server-held parent context and cross-checked with the persisted fenced task and job. Any failed predicate raises before quota, checkpoint, child rows, or parent state can be changed.

### Lineage tests

`backend/tests/test_delegation_admission.py` adds a fully persisted root → admitted child → nested-parent setup using disposable SQLite. The valid case admits a grandchild and verifies its root, parent and depth against the stored edge. It also retries the same nested request and verifies identical IDs and no additional quota charge.

Corruption cases independently alter or remove the incoming edge to test: missing edge, wrong parent execution, wrong child execution, wrong root, cross-owner edge, incorrect depth, cancelled/stale edge status, and mismatched parent checkpoint linkage. Every case rejects and verifies the parent execution/task/job, checkpoint count, request count and quota remain unchanged. The database’s unique child-execution constraint already prevents a duplicate canonical edge in normal schema; the helper additionally rejects any ambiguous multi-row result.

Existing root-level admission, duplicate idempotency, capacity rollback, Emergency Stop and worker non-claimability tests remain in place.

## Historical migration fixture provenance

The fixture is `backend/tests/fixtures/pre_m1_durable_schema_eb6d089.sql`. It was not hand-designed as a legacy schema:

1. `git archive` extracted the committed `backend/` tree at `eb6d089dcc8a167f0fb0cee8d1fbdd9954c6adc2` into an isolated temporary directory.
2. The archived revision’s own SQLAlchemy models and `app.core.database.init_db` were run against an empty disposable SQLite database using the installed project dependencies.
3. The resulting actual `sqlite_master` DDL was exported to the fixture.

That committed revision contains durable AgentExecution and AgentExecutionCheckpoint but has no `AgentExecution.root_execution_id`, `delegation_depth`, checkpoint `delegation_request_id`, delegation request table, or delegation edge table. The fixture is labelled with its source commit. M1 tables/columns are absent by assertion before the current migration is run.

The application has no `User` table or User ORM model at this revision. The fixture therefore preserves the established singleton owner identity on owner-scoped records rather than inventing a users schema. Test data includes existing conversations/messages, memory and source links, tasks, executions, background jobs/events, tool audit linkage, and checkpoints.

## Migration behavior verified

The migration test installs the historical fixture into a disposable SQLite file, inserts representative rows, and calls the current production `init_db(engine)` twice.

Verified results:

- All representative task, execution, job, checkpoint, conversation/message, memory, tool audit, and background-job event rows remain present with their relevant content and relationships unchanged.
- A historical execution with no parent is backfilled to `root_execution_id = id`, depth zero.
- A record whose `parent_execution_id` references a missing execution is preserved, but its new root remains `NULL`. A root lookup requiring self-root identity cannot select it. The migration does not invent ancestry; downstream admission therefore fails closed.
- The nullable checkpoint request link is added without fabricating a historical request relationship.
- Re-running `init_db` succeeds without duplicating or rewriting rows.
- `PRAGMA foreign_key_check` returns no violations. New edge/request/checkpoint FKs and the migration-created indexes are present. Child task/job/execution uniqueness and checkpoint version uniqueness are verified.
- SQLite cannot add the model-declared self-FK for `AgentExecution.root_execution_id` with this additive `ALTER TABLE` migration. The legacy table therefore lacks that FK after upgrade, as previously documented. Runtime owner/root/edge checks remain necessary; no table rebuild was introduced.

The “invalid legacy data” case is the historical missing-parent execution. Safe behavior is preservation with `root_execution_id` left null and no admission-eligible root identity. Migration does not abort or silently relabel that history. No destructive or production database migration was run.

## Verification results

| Command/check | Result |
|---|---:|
| Focused nested lineage and migration selection: `python -m pytest -p no:cacheprovider -q --basetemp .pytest-m1-3-focused tests/test_delegation_admission.py -k "nested_parent_lineage or nested_admission_rejects or pre_m1_historical_schema"` | **10 passed, 16 deselected** |
| Focused delegation/job regression suites: `python -m pytest -p no:cacheprovider -q --basetemp .pytest-m1-3-final tests/test_delegation_admission.py tests/test_jobs.py` | **91 passed** |
| Full backend suite: `python -m pytest -p no:cacheprovider -q --basetemp .pytest-m1-3-final` | **178 passed in 102.68s** |
| Desktop: `npm.cmd test -- --run` | **18 passed across 3 files** |
| TypeScript: `npx.cmd tsc --noEmit` | **passed** |
| Production build: `npm.cmd run build` | **passed**, 1,590 modules transformed |
| `git diff --check` | **passed** |

All database tests used disposable files below the backend test directory. The desktop suite/build used the authorized environment because sandboxed esbuild could not read the Vite config through its parent directory. No Code Integrity or execution policy was changed.

## Changed files

- `backend/app/agents/delegation.py` — canonical nested edge, ancestor state and yield-checkpoint validation.
- `backend/tests/test_delegation_admission.py` — valid/corrupt nested lineage cases and representative historical migration preservation/idempotence checks.
- `backend/tests/fixtures/pre_m1_durable_schema_eb6d089.sql` — SQLite DDL exported from committed pre-M1 revision `eb6d089`.
- `docs/audits/P2_2_4_6_M1_3_LINEAGE_MIGRATION_ASSURANCE.md` — this report.
- `docs/development/PROJECT_STATUS.md`, `README.md`, and `TECH.md` — M1.3 assurance status and boundaries.

Existing user changes and prior uncommitted M1/M1.1 files were preserved. Nothing was staged, committed, pushed, reset, cleaned, or discarded.

## Remaining limitations

- Child execution, child worker claiming, public admission, and parent resumption remain unavailable. M1 is still not an end-to-end delegation feature.
- The additive `root_execution_id` column on upgraded legacy databases has no SQLite self-FK; runtime validation remains required.
- Historical executions with missing/ambiguous parent provenance remain preserved but are not eligible for nested admission. No historical relationships are fabricated.
- SQLite guarantees here remain within the documented single-process writer model.

**Assessment:** the two deferred assurance gaps are closed for this milestone. This does not authorize M2 or claim production readiness for delegation.
