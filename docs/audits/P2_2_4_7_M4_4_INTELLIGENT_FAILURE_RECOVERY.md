# P2.2.4.7 M4.4 — Intelligent Failure Recovery

**Status:** Implemented and verified for the existing local, sequential SQLite architecture.

## Lifecycle coverage

M4.4 adds an owner-scoped failure-assessment and recovery-proposal lifecycle:

1. A failed, cancelled, retry-wait, or terminal child task is assessed from persisted M2 evidence.
2. The system classifies application, provider, policy, dependency, expiry, cancellation, or uncertain side-effect failures.
3. It reports existing M2 retry eligibility, M3.1 replacement candidates, corrective-task/replan options, or human intervention.
4. The assessment is fingerprint-bound and persisted with sanitized append-only history.
5. Material recovery requires an explicit owner decision.
6. Admission reuses M4.3 to create only a revised plan proposal.
7. The revised proposal still requires M3.3 approval and separate M3.3 admission before M2/M3.4 execution.

No recovery action creates a new retry job or executes a child task. Uncertain external side effects are never replayed.

## Changed implementation

- Added `backend/app/agents/recovery.py` for deterministic classification, recovery options, provenance fingerprints, explicit decisions, and M4.3 reuse.
- Added `AgentFailureRecovery` and `AgentFailureRecoveryEvent` persistence plus append-only SQLite triggers.
- Added owner-authenticated assess, list, decision, history, and admission API routes.
- Added Pydantic recovery request and response contracts.
- Added desktop recovery API methods, types, and explicit analyze/approve/reject/admit controls.
- Added concurrency, stale-state, privacy/permission, Emergency Stop, uncertainty, loop-limit, and append-only audit tests.

## Verification evidence

At implementation completion:

- Focused recovery and integration selection: **88 passed**, exit code 0.
- Full backend suite: **384 passed**, exit code 0, in 231.84 seconds.
- Desktop Vitest suite: **23 passed**, exit code 0 across 3 files.
- Standalone TypeScript check: exit code 0.
- Production desktop build: exit code 0; 1,590 modules transformed.
- `git diff --check`: exit code 0.

The focused and full runs use temporary writable pytest cache and SQLite basetemp paths.

## Security findings

- Recovery decisions and history are owner-scoped.
- Raw failure summaries and credential-shaped evidence are not persisted in recovery records or events.
- Assessment and decision writes are serialized by the existing SQLite write fence.
- Recovery fingerprinting binds source job, execution, checkpoint, task, registry, plan, privacy, and failure state.
- Registry, permission, and privacy changes block stale assessments.
- Emergency Stop is rechecked during assessment, decision, and admission.
- SecurityAuthority remains the gate for recovery operations.
- The implementation does not read memory or shared grants during classification.
- Replacement candidates reuse M3.1 routing and remain constrained by the source capability/privacy ceilings.
- M2 remains authoritative for retries and uncertain-side-effect handling.
- Material recovery never bypasses explicit plan approval or separate plan admission.

## Remaining limitations

- This is an offline proposal and approval layer, not an automatic recovery executor.
- The existing M2 retry mechanism is merely identified; it does not perform a new retry directly from M4.4.
- Already-dispatched OS/provider operations cannot be recalled.
- A crash while an external provider call is being reconciled remains subject to M2 uncertain-side-effect fail-closed behavior.
- Assessment ranking is deterministic and evidence-based, not provider-generated semantic diagnosis.
- The authentication model remains one local owner rather than multi-tenant identity.
- No live cloud provider, physical Tauri/WebView, distributed worker, load, or hardware acceptance claim is made.
- Recovery and replanning remain limited to three attempts per lineage.

## GO/NO-GO

**GO** for M4.4 within the documented single-process, local SQLite, sequential execution scope. This is not a production-readiness certification.
