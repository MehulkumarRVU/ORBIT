# M3.4 Controlled Multi-Agent Execution Orchestration

**Status:** Implemented and verified for the existing single-process, sequential SQLite worker architecture. This is not a production-readiness certification.

## Architecture findings

- M3.2 persists a canonical, fingerprinted decomposition proposal; M3.3 binds explicit approval and atomic admission to the exact owner, root, plan and child batch.
- M2 already provides atomic child admission, internal claim and authorization, fenced leases/checkpoints, child execution, and verified parent resumption. Ordinary job claiming excludes delegated children.
- The missing link was controlled advancement of admitted plan children. The child lifecycle did not enforce dependency readiness, and generic parent-resumption checkpoint validation treated a step index as the step identity.

## Implementation

- The existing worker now advances only the earliest dependency-ready admitted-plan child through M2's delegated claim, authorization and execution path. Child boundaries revalidate the plan snapshot, owner, agent definition fingerprints, permission/privacy ceilings and successful dependency records.
- Reconciliation stops queued descendants when a required child fails, is cancelled, or the admitted plan no longer validates. Emergency Stop remains authoritative. No uncertain external side effect is replayed.
- Parent resumption remains the M2 result-manifest flow and starts only after every required child has a coherent successful terminal checkpoint. Its yield checkpoint now records the actual parent step identity.
- Progress is projected from existing durable task/job/execution/checkpoint/resume/event records. An owner-scoped status endpoint and desktop progress display were added; no automatic approval or admission trigger was added.
- No new tables, migrations, public delegation API, execution engine, or dependencies were introduced.

## Verification

- Focused plan/API integration tests: **22 passed in 24.31s**, exit code **0**. They cover sequential dependency gating, verified parent resumption, failure/cancellation, modified plan, registry change after admission, Emergency Stop, API status states, and atomic-admission rollback.
- Full backend suite: **341 passed in 275.67s**, exit code **0**. Used writable temporary pytest cache, basetemp, and SQLite paths.
- Desktop Vitest: **20 passed** across **3 test files**, exit code **0**.
- `npx tsc --noEmit`: exit code **0**.
- `npm run build`: exit code **0**; Vite 6.4.6 transformed 1,590 modules.
- `git diff --check`: exit code **0**.

## Security and limitations

- Approval and admission remain separate. Existing owner checks, SecurityAuthority, Emergency Stop, M2 claim tokens/generations, leases, checkpoints and parent result verification remain required.
- Execution is sequential in the current single-process worker. SQLite coordination is not a distributed-worker guarantee.
- Cancellation and Emergency Stop prevent future work at cooperative boundaries; they cannot undo an external side effect already dispatched. Uncertain outcomes fail closed without automatic replay.
- No parallel inference or unrestricted recursive delegation is enabled.

## Recommendation

**GO for M3.4** within the documented local, sequential SQLite scope. Do not interpret this result as authorization for distributed workers, parallel inference, automatic approval, or replay of uncertain side effects.
