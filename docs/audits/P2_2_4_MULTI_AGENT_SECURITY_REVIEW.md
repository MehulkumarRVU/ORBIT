# P2.2.4.1 — Multi-Agent Security Review

**Scope:** Read-only review for future delegation. This is not implementation authorization.

## Conclusion

The current single-agent path has centralized tool authorization, approval binding, lease fencing, Emergency Stop, allowlists and daily policy controls. These controls do not yet constitute an agent-to-agent permission system. Future children must not call tools/providers directly or treat role names/model output as authority.

Current ORBIT is single-owner, not multi-tenant. `BackgroundJob.owner_id` and `ApprovalRequest.owner_id` exist; `AgentTask`, `Conversation` and `Memory` have no owner column. Resolve this before claiming per-owner delegation or context isolation.

## Current boundaries

- `backend/app/main.py` applies `require_owner_auth` to `/api/v1` with narrow exceptions. `backend/app/security/auth.py` supports token auth or loopback-only requests without a token.
- `tools_and_agents.py::_job_owner_id` maps the authenticated actor to singleton `owner`; secrets are not stored as owner identity.
- `AgentOrchestrator` checks `SecurityAuthority`, reserves a task and routes tools through `ToolRegistry`.
- `ToolRegistry.execute` checks the execution fence and SecurityAuthority before dispatch. Unknown tools fail closed; sensitive tools require exact approval or an existing permitted daily policy.
- `ApprovalRequest` binds owner, task, step and exact action/resource/payload with single-use consumption. It does not bind parent/child IDs or agent definition version.
- Emergency Stop is global and persisted; an already-started synchronous external operation may finish.
- Daily policy is enforced centrally by SecurityAuthority. A child must not gain another quota path.
- `JobLeaseFence` checks owner, token, generation, expiry, cancellation and timeout. `MemoryService` filters private memory unless explicitly requested, while current agent orchestration does not retrieve memory.

## Findings

### High design blockers

**S-01 — Capability intersection absent.** ToolRegistry is shared and has no agent capability identity. Future dispatch must enforce `owner grant ∩ parent effective capabilities ∩ child definition capabilities ∩ current global policy`, in addition to current P2.2 controls. Model output cannot expand this set.

**S-02 — Ownership/context scope absent from task and user data.** AgentTask, Conversation and Memory are not owner-scoped. A schema and legacy-row mapping design must precede delegated isolation. Child context must be minimized and explicitly granted.

**S-03 — Approval is not delegation-bound.** Existing binding is strong for one task/step/operation, but future approval must also identify parent run, child task/run and definition version. Parent approval cannot authorize arbitrary child actions.

**S-04 — Provider route can relax privacy.** The router may fall back from local Ollama to configured cloud for `auto`; planner currently uses `auto`. Child privacy must inherit the stricter parent ceiling, and cloud fallback must be blocked for local-only/private context.

### Medium design blockers

**S-05 — Agent identity/registry missing.** There are no stable agent IDs or server-resolved principals. Unknown, disabled, stale or spoofed IDs must fail closed.

**S-06 — Delegated output is prompt-injection input.** Child results and retrieved material are untrusted data, not policy. Use bounded typed results, provenance and normal validation before any later action.

**S-07 — Parent/child lifecycle absent.** No delegation graph or cancellation cascade exists. Parent cancellation, child creation and completion need CAS-protected owner-scoped rules; Emergency Stop must cover every descendant.

**S-08 — Delegation audit provenance absent.** Existing tool/job events do not identify delegator, delegate, definition version, context grant or aggregation. Add redacted correlated append-only events before enabling delegation.

These are gaps for a future feature; they do not mean current code already implements unsafe child delegation.

## Required invariants

1. Agent definitions describe maximum capability; they do not grant it.
2. Effective child rights can only decrease down the delegation chain.
3. Parent and child share an authenticated owner; cross-owner graph edges fail closed.
4. Tool dispatch keeps SecurityAuthority, Emergency Stop, approval/daily policy, allowlist and lease/cancellation checks.
5. Approval binds owner, parent, child, definition version, step and exact operation; reuse across children is denied.
6. Context is deny-by-default; no implicit private memory/conversation inheritance.
7. Results cannot mutate registry, policy, schemas, approvals or permission state.
8. Depth, child count, active jobs, time, input/output bytes and model concurrency are bounded.
9. Parent cancellation prevents new children and cooperatively cancels running descendants.
10. External operations already dispatched are documented as non-revocable best effort.

## Implementation verification gates

Before any child tool execution, test privilege escalation, spoofed identities, cross-owner task/approval/context access, approval replay, private-memory leakage, cloud fallback under local-only context, malicious child-result instructions, Emergency Stop, cancellation/enqueue/completion races, stale lease generations, SQLite migration and queue pressure. Use disposable databases and mocked providers/tools only.
