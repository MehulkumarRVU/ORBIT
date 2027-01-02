# P2.2.4.7 M2.5 — Delegation Hardening and Acceptance

## Verdict

**GO for the documented local, single-process, sequential SQLite scope.** The complete backend regression suite passes, and the admission-to-resumption lifecycle is covered by production-path integration tests with local inference/tool behavior controlled by test doubles. This is an automated acceptance result, not a production-readiness or multi-process safety claim.

## Scope reviewed

M2.5 reviewed the existing M2.1 child claim, M2.2 execution authorization, M2.3 child execution, and M2.4 parent resumption. It did not add runtime features, infrastructure, schema changes, public delegation endpoints, parallel inference, or recursive child execution.

Key implementation paths inspected:

- `backend/app/agents/delegation.py` — admission, immutable batch/lineage validation, and parent yield.
- `backend/app/jobs/delegated_claims.py` — child claim, authorization, worker claim, and dispatch-boundary revalidation.
- `backend/app/agents/orchestrator.py` and `backend/app/jobs/worker.py` — child execution, checkpoint writes, cancellation/fencing, result settlement, and ordinary worker isolation.
- `backend/app/agents/parent_resumption.py` — child-result validation, durable resume intent, parent authorization, and resume checkpoint.
- `backend/app/agents/checkpoints.py`, `backend/app/agents/task_reservation.py`, `backend/app/jobs/fencing.py`, and `backend/app/jobs/service.py` — generation, lease, reservation, and cancellation checks.
- `backend/app/models/entities.py` and `backend/app/core/database.py` — durable lifecycle records, additive SQLite initialization, append-only triggers, and transition constraints.

## Lifecycle and failure-path evidence

The complete success test in `backend/tests/test_delegation_admission.py::test_successful_child_completion_resumes_exact_parent_once` now checks the persisted records at each boundary:

1. Admission leaves the parent yielded and the child job queued, with the claim bound to the admitted child identities.
2. Child worker claim advances job ownership generation; authorization remains bound to the exact claim token and generation.
3. Child execution completes under the same logical execution ID and appends a terminal checkpoint. The parent is still waiting at this point.
4. Reconciliation persists one queued resume intent with a result digest and queues the exact parent job.
5. Parent resumption uses a worker generation, commits a parent checkpoint, completes the exact parent execution, and settles the resume intent once.
6. The test cross-checks the child edge, child claim, child terminal checkpoint, parent resume checkpoint, request, quota, jobs, tasks, and execution identities.

`backend/tests/test_delegation_admission.py::test_public_ordinary_job_api_cannot_enqueue_an_admitted_child` exercises the authenticated ordinary `/api/v1/jobs` route with a genuinely admitted child task. It verifies the route returns 409 and a before/after protected-state snapshot is identical. `test_worker_executes_multiple_admitted_children_sequentially` admits and authorizes two children, then verifies one child is completed per `process_once` call and the other remains queued until the next sequential turn.

The existing delegation and job suites exercise the requested negative cases, including stale/expired/replaced claims, wrong owner, malformed authorization, invalid lineage, duplicate claim/reconciliation, Emergency Stop, registry and privacy changes, cancellation, child failure, expired unstarted claim, uncertain dispatch, parent-resume crash recovery, invalid child result/checkpoint provenance, and migration compatibility. Tests use disposable SQLite databases; router output and tool dispatches are controlled or mocked. No live external side effect is used as test evidence.

Sequential execution is enforced by the single worker loop, and concurrent child claim tests require exactly one winner. Admission tests cover the canonical owner-scoped `ORBIT_JOB_MAX_PENDING` limit at 25, 100, and 125 and concurrent capacity boundaries. The bounded root/child/depth and daily delegation limits are enforced in admission and resume validation; no parallel child execution or unrestricted recursion is enabled.

## Migration and compatibility

No migration or schema change was made in M2.5. Existing migration tests exercise fresh initialization, repeated `init_db`, representative pre-M1 migration, M1 manifest compatibility/fail-closed behavior, foreign-key checks, and retained record identities. Existing manifest rows without proof of original child identity remain rejected instead of being reconstructed.

## Verification

The M2.5 test additions were run against isolated SQLite files. The focused delegation suite and complete backend suite used a writable pytest cache and temporary base directory outside the repository; test process exit status was 0.

- Focused additions: `3 passed` (expanded lifecycle consistency, public API bypass rejection, and sequential two-child processing).
- Delegation admission suite: `143 passed`.
- Full backend suite: `295 passed`.
- `git diff --check`: passed.

The full-suite run did not include desktop checks because M2.5 is a backend lifecycle acceptance milestone and does not modify desktop code.

## Security assessment and remaining limits

- Claim, job, execution, task reservation, checkpoint, and parent-resume identities remain owner-scoped and fenced. Revalidation occurs before delegated dispatch through the existing execution fence.
- Emergency Stop, SecurityAuthority, ToolRegistry, persisted privacy ceilings, registered permissions, and owner/task lineage remain mandatory. Ordinary job enqueue cannot consume an admitted child.
- A `dispatching` checkpoint without a committed result is uncertain and is not automatically replayed. Cancellation and Emergency Stop prevent subsequent cooperative dispatches but cannot roll back an already-started OS/provider operation.
- The worker is supported only as one local process using SQLite. Multiple worker processes are not an accepted deployment mode. SQLite file access by a local OS principal is outside the application-level authorization boundary.
- Parent resumption is bounded to the supported root parent path; nested/recursive delegated execution is not enabled. There is no public child-admission API or desktop delegation UI, and context sharing remains unavailable.
- Automated tests do not prove performance under production model load, physical Windows/WebView2 behavior, or live external integrations. Human approval waiting is not a durable suspended-worker workflow.

## Files changed in M2.5

- `backend/tests/test_delegation_admission.py` — expanded end-to-end state consistency assertions and added public ordinary-job API rejection coverage.
- `docs/audits/P2_2_4_7_M2_5_DELEGATION_HARDENING_ACCEPTANCE.md` — this acceptance report.
- `docs/development/PROJECT_STATUS.md`, `README.md`, and `TECH.md` — current delegation status and limitations.
