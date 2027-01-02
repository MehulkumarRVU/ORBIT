# ORBIT M3.3 — Controlled Plan Approval & Execution Admission

## Result

**GO for the documented local, single-process SQLite architecture.** M3.3 introduces a persisted approval lifecycle for M3.2 proposals and atomically admits only the exact owner-approved plan through the existing M1–M2 authorization and delegation mechanisms. Approval itself creates no children, delegation edges, or jobs, and does not trigger admission. No M3.4 work is included.

The existing `ORBIT-M1-FIX` worktree contained uncommitted M2.5, M3.1, M3.2, and partial M3.3 work before this verification. Those changes were preserved and integrated, not reset or committed.

## Lifecycle and binding

- Lifecycle states are `proposed`, `approved`, `rejected`, `expired`, and `revoked`. The one-hour admission window starts with the persisted proposal.
- Approval is owner/root-task scoped and bound to the canonical plan SHA-256. The fingerprint covers the root and child agent identities, registry versions/fingerprints, capability and tool-category permissions, provider preference, privacy ceilings, dependency graph, and sequential execution order.
- The server loads the persisted task and plan and validates the exact owner, root, fingerprint, current registry definitions, permission/privacy intersections, and dependency ordering. Client-supplied status or approval IDs cannot authorize admission.
- SQLite `BEGIN IMMEDIATE` serializes approval decisions and job admission. The worker revalidates before passing the batch to the existing atomic M1 admission transaction, which binds the approval, checks SecurityAuthority/Emergency Stop, charges the existing quota, persists the complete child set and jobs, and yields the parent together.
- Admission rollback removes the request binding and all partially inserted child tasks, edges, jobs, checkpoints, and quota changes. Root job submission and approval decisions are idempotent; delegation replay uses the existing M1 persisted batch validator.
- Revocation before admission cancels queued root jobs and cooperatively cancels running root jobs. Emergency Stop revokes and audits all unadmitted proposed/approved plans in its cancellation transaction. Plans already admitted retain their historical approval while the existing Emergency Stop path cancels their tasks, jobs, and edges.
- The desktop displays the proposed subtasks and provides distinct approve/reject and admit actions. Admission uses a stable idempotency key derived from the root task and plan fingerprint. Owner-scoped `GET /api/v1/agent/tasks/{task_id}/decomposition/events` returns sanitized lifecycle metadata; event rows are append-only and do not store plan text or credentials.

## Security boundaries and limitations

- SecurityAuthority and Emergency Stop remain mandatory at approval, job creation, and child admission; plan approval does not grant tool authorization or widen capabilities/privacy.
- No automatic admission follows approval. No parallel inference, unrestricted recursion, context grants, new public delegation API, or change to the M2 sequential worker was added.
- Cancellation is cooperative after external dispatch begins; ORBIT cannot reverse an already-started OS/provider side effect.
- Deployment remains the existing local single-process SQLite model, not distributed workers or multi-tenant identity.

## Verification

Commands were run from `backend` or `apps/desktop` in the requested worktree.

| Verification | Result |
|---|---:|
| Focused `test_agent_plan_approval.py`, `test_agent_decomposition.py`, `test_delegation_admission.py`, and the M3.3 API test | **177 passed in 114.55s** |
| Full backend suite with writable `%TEMP%` pytest cache and basetemp | **336 passed in 183.59s** |
| Full desktop Vitest suite | **19 passed** |
| Desktop TypeScript check and Vite production build (`npm run build`) | **Passed** |
| `git diff --check` | **Passed** |

The full backend run used:

```powershell
$cache = Join-Path $env:TEMP 'orbit-m33-pytest-cache'
$base = Join-Path $env:TEMP 'orbit-m33-pytest-tmp'
python -m pytest -q -o "cache_dir=$cache" --basetemp $base
```

Focused checks cover explicit approval, owner/fingerprint validation, duplicate/concurrent approval, modified and stale plans, registry-version and agent-permission changes, privacy-ceiling changes, expiry, revocation, Emergency Stop, idempotent job admission, atomic batch admission, rollback injection, and safe audit events.

## Changed for this completion

- Backend: Emergency Stop lifecycle updates and safe owner-scoped plan-event history.
- Desktop: explicit proposal review, approval/rejection, and separate idempotent admission.
- Tests and milestone documentation for lifecycle behavior and verification.

No unresolved M3.3 blocker was found. This is a milestone acceptance result within the listed architecture limits, not a production-readiness claim.
