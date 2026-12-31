# P2.2.4.6 M1.9 — Queued Generation Integrity Remediation

## Result

The M1.8 queued-generation replay gap is closed by pinning initial generation provenance in each newly admitted immutable child manifest and validating all three generation domains in the shared lifecycle predicate. Both nested admission and replay use the same validator inside BEGIN IMMEDIATE.

No schema or dependency changed. Existing generationless M1.5 manifests remain compatible only while the complete child batch is still unclaimed in initial generation-zero queued state. Delegated child execution, worker claiming, public admission, and parent resumption remain unavailable.

## Generation invariants

Admission establishes three distinct values at zero:

| Field | Meaning | Initial admitted value | Later relationship |
|---|---|---:|---|
| BackgroundJob.ownership_generation | Fences a worker claim/lease | 0 | When running, positive and equal to AgentExecution.ownership_generation. |
| AgentExecution.ownership_generation | Fences the logical execution against the job owner generation | 0 | When running, equal to its current job generation. |
| AgentTask.execution_generation | Fences the task reservation | 0 | Independent of job generation; when running, positive and bound to the reservation token/owner and checkpoint reservation generation. |

They must not all be equated after claim: the worker/job fence and task reservation are separate monotonic ownership domains. The running-state validator requires the job and execution generations to match, while the task reservation generation is independently positive and its lease cannot outlive the job lease.

## Implementation

- _ADMISSION_GENERATION_PINS defines the trusted initial tuple: job 0, execution 0, and task reservation 0 (backend/app/agents/delegation.py:48). Child admission stores these values beside each child’s immutable ID manifest (delegation.py:728-745). The request immutability trigger continues to protect that manifest after insertion; no DDL change was needed.
- _validate_persisted_batch() now recognizes either the new generation-pinned manifest or the prior M1.5 identity-only manifest (delegation.py:290-323). New pins must contain exactly the three expected keys, each a JSON integer; booleans, strings, missing keys, extra keys, and altered values fail. The complete ordered identity manifest is still compared exactly.
- The queued lifecycle branch requires the admitted edge/task/execution/job states, no reservation or worker ownership, no leases/retry/cancellation/completion, task reservation generation 0, job/execution ownership generations 0, job attempt count 0, and no job or execution start/checkpoint history (delegation.py:140-158). This closes independent and coordinated generation changes.
- A legacy M1.5 identity-only manifest can pass only the same initial unclaimed generation-zero queued state. It cannot establish a running child generation. New pinned manifests can validate a coherent running record: task/execution/job statuses match, tokens exist, leases are live and bounded, job and execution generations agree and exceed the pinned baseline, task reservation generation is independently positive, and job attempt/start plus execution checkpoint/start metadata exists (delegation.py:163-184).
- The call remains inside _validate_persisted_batch(), used before replay returns (delegation.py:563-583) and by nested lineage validation (delegation.py:383-415). Invalid provenance raises before an admission result is formed; no row is repaired.

## Compatibility and lifecycle limits

M1.5 manifests contain the ordered generated IDs but not generation pins. The original M1 admission path creates new child tasks/jobs/executions with generation zero, and the worker has always excluded delegated_agent_task_execution claims (delegation.py:760-774; backend/app/jobs/worker.py:601-626). That gives a safe compatibility rule for a legacy manifest only if all child rows still match the unclaimed zero-generation state. A legacy row with a nonzero/active generation is rejected because its ownership history cannot be reconstructed from that older manifest. Rows with a NULL identity manifest continue to fail closed under M1.5 behavior.

M1 does not implement child terminal execution. Edge admitted remains the only successful replay status; owner cancellation and Emergency Stop set it to cancelled and terminalize the yielded parent. Completed/failed child outcomes and edge transitions remain unsupported until a separately authorized child-execution milestone. No claim of completed side-effect semantics is made.

## Regression coverage

Disposable SQLite tests cover:

- Job generation changed independently; execution generation changed independently; both changed together; task reservation generation changed; negative/stale generation.
- Missing or malformed generation-pin fields, including string 0 instead of an integer.
- The original M1.8 coordinated 0-to-5 corruption and no-return/no-mutation failure.
- Valid pinned queued replay and concurrent replay without duplicate quota charging.
- Valid legacy identity-only manifest replay at initial zero generations; invalid old histories fail closed.
- Valid nested admission where task reservation generation 1 differs from matching job/execution generation 2.
- Nested admission rejection after a child job generation mismatch and full protected-state snapshot preservation.
- Existing cancelled/failed/expired status, immutable manifest/hash, ordering, lineage, privacy/permission, migration, Emergency Stop, capacity, and synchronous-child restrictions.

The generation corruption cases and legacy/nested tests are in backend/tests/test_delegation_admission.py:657-805,824-995. _protected_state_snapshot() includes tasks, executions, delegation requests/edges, checkpoints, jobs, and daily quota (:391-402).

## Verification

| Check | Result |
|---|---:|
| Final focused generation group (python -m pytest -p no:cacheprovider --basetemp=.pytest-m1-9-final-focused -q tests/test_delegation_admission.py -k "generation or valid_nested_parent_lineage or legacy_identity_manifest") | **11 passed, 57 deselected** |
| Focused lifecycle, replay, lineage, and migration selection (python -m pytest -p no:cacheprovider --basetemp=.pytest-m1-9-final-lifecycle -q tests/test_delegation_admission.py -k "generation or idempotent_replay_rejects_corrupt_batch or nested_admission_rejects_invalid_persisted_parent_edge or valid_nested_parent_lineage or valid_concurrent_replay or legacy_m1_request_without_identity_manifest or pre_m1_historical_schema") | **50 passed, 18 deselected** |
| Final delegation and job suites (python -m pytest -p no:cacheprovider --basetemp=.pytest-m1-9-final-delegation-jobs -q tests/test_delegation_admission.py tests/test_jobs.py) | **133 passed** |
| Full backend (final source: python -m pytest -p no:cacheprovider --basetemp=.pytest-m1-9-final-full -q) | **220 passed** |
| Desktop (npm.cmd test -- --run) | **18 passed across 3 files** |
| TypeScript and production build (npm.cmd run build, executes tsc && vite build) | **Passed**, 1,590 modules transformed |
| git diff --check | **Passed** after final documentation edit. |

The first generation-focused run exposed a test expectation mismatch: a tampered generation on the active nested parent job is rejected earlier by _assert_live_claim() with ExecutionFenceLost, before child-batch validation. The test was corrected to accept the documented fail-closed ownership exception; the final generation-focused, delegation/job, and complete backend runs passed. No user database or external side effect was used.

## Changed files and remaining limits

- backend/app/agents/delegation.py — immutable admission-generation pins and lifecycle validation.
- backend/tests/test_delegation_admission.py — generation, compatibility, nested-state, and preservation regressions.
- README.md, TECH.md, and docs/development/PROJECT_STATUS.md — generation behavior and current feature boundary.
- This report.

There is no schema migration and no new dependency. Child jobs remain unclaimable, so live child execution and terminal child lifecycle behavior are not verified or enabled. The existing additive SQLite self-FK limitation and single-process deployment scope remain. No M2 work, Git staging, commit, or push occurred.
