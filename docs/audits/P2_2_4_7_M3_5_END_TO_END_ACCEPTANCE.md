# M3.5 End-to-End Orchestration Reliability & Acceptance

**Status:** Acceptance of the existing M2-M3 lifecycle, limited to the documented single-process, sequential SQLite architecture. This is not a production-readiness certification.

## Architecture findings

- M3.1 routing and M3.2 decomposition persist a bounded plan proposal; generation alone does not admit or execute subtasks.
- M3.3 binds explicit approval to the persisted owner, root, fingerprint, registry pins, permissions, privacy ceilings, and dependencies. A separate idempotent root-job request is required for admission.
- Admission revalidates the persisted approval and plan inside the existing atomic M1 child-admission transaction. Existing quota, owner, SecurityAuthority, Emergency Stop, capability, privacy, and queue checks remain authoritative.
- M3.4 advances dependency-ready work through the existing M2 child claim, authorization, lease, checkpoint, and sequential worker paths. Parent resumption remains gated by verified child-result provenance and the existing result manifest.
- Plan status is projected from persisted task, job, execution, checkpoint, resume, and plan-event records. No second execution engine or new runtime schema is required.

## Lifecycle acceptance

Added an API-to-worker regression in `backend/tests/test_api.py` covering coordinator routing for a complex objective; persisted proposal state; refusal to enqueue before approval; explicit approval; separate, duplicate-idempotent job admission; sequential two-child execution; status inspection between child completions; worker replacement at that boundary; parent resumption; and the final root task/result/status.

`backend/tests/test_agent_plan_approval.py` additionally asserts that the persisted completion audit contains exactly one event for each completed child ordinal, and that reconciliation creates one parent-resume intent. Existing tests in `test_agent_plan_approval.py`, `test_delegation_admission.py`, `test_jobs.py`, `test_api.py`, `test_agent_decomposition.py`, `test_agent_routing.py`, and `test_agent_registry.py` supply the failure and recovery cases listed below.

## Reliability and security findings

- Existing regressions cover child failure, cancellation, expiry, dependency failure propagation, worker crash/recovery, and fail-closed handling of uncertain dispatch without automatic replay.
- Existing regressions cover duplicate approval, admission, child completion/reconciliation, and parent resumption; concurrent admission/claim paths are protected by SQLite write serialization and generation/lease fences.
- Existing regressions cover stale claims/generations, wrong-owner access, modified plans, stale registry fingerprints, permission/privacy changes, Emergency Stop, ordinary job API bypass attempts, invalid result provenance, and partial-admission rollback.
- Approval is not treated as execution authority. SecurityAuthority, Emergency Stop, owner scope, current registry definitions, permission/privacy ceilings, live worker claims, exact generations, and leases remain mandatory at execution boundaries.
- Audit/status surfaces are owner-scoped and use safe lifecycle metadata and failure classifications. Tests verify event payloads do not expose plan text or approval binding hashes.
- No production-code security defect was identified or changed in this acceptance task. No live external service or irreversible side effect was invoked.

## Findings and changes

- The first end-to-end test attempt failed because its disposable database had no active `agent_delegate` daily-policy row. The persisted error was a fail-closed `PermissionError` from the existing admission budget guard, whose underlying cause was `DelegationAdmissionError: No sufficient active daily delegation policy is configured.` The test fixture now seeds the required policy. This was an acceptance-fixture omission, not a runtime defect.
- The new completion-event assertions passed with exactly one event for each completed child ordinal; no duplicate completion event was found.
- Runtime source, schema, migrations, and dependencies were not changed. Changes are limited to acceptance tests and documentation.

## Desktop and API

The desktop continues to present approval and admission as distinct explicit actions and displays approval state, orchestration status, current subtask, assigned agent, per-subtask status, and safe failure text from the owner-scoped status route. The new backend integration verifies that status reflects persisted progress after a worker replacement. Existing desktop tests include the status API route/encoding contract, and TypeScript plus production build validation checks the desktop. There is no dedicated browser-render test for recovered status presentation; this remains a verification limitation.

## Verification

- Focused M2-M3 lifecycle selection: **171 passed, 120 deselected in 130.95s**, exit code **0**.
- Updated full lifecycle API integration: **1 passed in 7.45s**, exit code **0**.
- Full backend suite: **342 passed in 221.35s**, exit code **0**.
- Desktop Vitest: **20 passed across 3 files**, exit code **0**.
- `npx tsc --noEmit`: exit code **0**.
- Desktop production build (`npm run build`): exit code **0**; Vite transformed **1,590 modules**.
- `git diff --check`: exit code **0**.
- Backend tests use writable temporary pytest cache and basetemp directories and a temporary SQLite URL under `%TEMP%`.

## Changed files

- `backend/tests/test_agent_plan_approval.py`
- `backend/tests/test_api.py`
- `README.md`
- `TECH.md`
- `IMPLEMENTATION.md`
- `docs/development/PROJECT_STATUS.md`
- `docs/audits/P2_2_4_7_M3_5_END_TO_END_ACCEPTANCE.md`

## Remaining limitations and production-readiness gaps

- Only a local, single-process sequential worker is supported; multi-process or distributed worker behavior is not certified.
- External side effects are at-most-once at uncertain dispatch boundaries: an uncertain operation is not replayed, but the system cannot prove exactly-once completion or roll back an already-dispatched action.
- No parallel inference, unrestricted recursive delegation, live external integration, production load/stress run, or production deployment review was part of this acceptance.
- The desktop recovered-status path lacks a browser-render regression. Packaged Windows/WebView behavior and physical-device validation are not established by these tests.
- Owner persistence is not evidence of multi-tenant authentication or isolation beyond the current authentication design.

## Recommendation

**GO for M3.5 acceptance within the documented local, sequential, single-process SQLite scope.** This is not production certification or authorization for distributed execution, parallel inference, automatic approval, or replay of uncertain side effects.
