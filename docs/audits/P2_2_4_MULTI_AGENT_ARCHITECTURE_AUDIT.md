# P2.2.4.1 — Multi-Agent Orchestration Architecture Audit

**Phase:** Read-only audit. No implementation is authorized. P2.2.4.2 remains gated on explicit approval.

## Executive assessment

ORBIT currently has a bounded single-task planner/executor, not a multi-agent system. `AgentOrchestrator.plan` creates up to six tool steps and `execute` processes them sequentially. One in-process `JobWorker` runs the fixed `agent_task_execution` handler. There is no agent registry, stable agent identity, child-task relationship, dependency graph, delegation protocol, per-agent permission set, or result aggregation layer.

The current SQLite engine can support bounded, sequential local delegation without Redis/Celery or new AI providers. The primary work is a secure domain model: versioned agent definitions and run identities, owner-scoped task relationships, capability intersection, exact child approval binding, explicit context projection, parent/child cancellation and audit correlation. Parallel execution should wait for measured hardware headroom.

## Source-level inventory

| Area | Inspected implementation | Status |
|---|---|---|
| Planning/execution | `backend/app/agents/orchestrator.py::AgentOrchestrator.plan/execute`; plans are sanitized and steps execute sequentially. | Single agent/task implemented; delegation missing. |
| Task persistence | `backend/app/models/entities.py::AgentTask`; objective, JSON steps, status/result, approval flag and one execution owner/token/generation/lease. No owner ID, agent ID, parent/child or dependency. | Partial, single-owner task model. |
| Tool boundary | `backend/app/tools/registry.py::TOOL_SPECS`, `ToolRegistry.execute`; fixed allowlist and SecurityAuthority/fence checks. No caller-agent identity/capabilities. | Shared secure boundary; agent-specific capabilities missing. |
| Providers | `backend/app/intelligence/base.py`, `local_provider.py`, `cloud_provider.py`, `router.py`; local-first Ollama and optional cloud. Planner uses `preference="auto"`. | Shared routing implemented; per-agent policy missing. |
| Memory | `backend/app/memory/service.py::MemoryService`; lexical retrieval and privacy filter. `ConversationService` uses it; `AgentOrchestrator` does not. `Memory` and `Conversation` lack owner columns. | User-level single-owner behavior; delegation context missing. |
| Durable work | `backend/app/jobs/service.py::JobService.create_agent_execution`, `backend/app/jobs/worker.py::JobWorker`; fixed job type, sequential worker, fenced leases and cancellation. | Single-task execution implemented; graph semantics missing. |
| Security | `backend/app/security/authority.py::SecurityAuthority`, `approvals.py`; global Emergency Stop, exact owner/task/step/action/resource/payload approvals, daily policy and allowlists. | Existing tool protections implemented; delegation provenance missing. |
| API/UI | `backend/app/api/v1/tools_and_agents.py`; `apps/desktop/src/pages/MemoryAndAgentsView.tsx`, desktop API service/types. | Single task/job UI; delegation graph/progress missing. |

`main.py` enforces owner authentication across `/api/v1` except narrow health/pairing routes. The current stable identity is the single string `owner` (`_job_owner_id`); task, conversation and memory rows are globally stored. This is not multi-user isolation, and multi-agent work must not imply otherwise.

## Capability status

**Implemented:** bounded plan generation; server-derived approval requirements; sequential steps through a static tool allowlist; SQLite jobs with idempotency, atomic claims, generation fencing, cancellation, recovery and event history; exact single-use task/step approvals; Emergency Stop, SecurityAuthority and daily policies; local-first provider routing; private-memory filtering for conversation use.

**Partial:** AgentTask execution reservation is not agent identity; job owner scope does not extend to task/conversation/memory records; provider selection has no durable per-agent policy/resource ceiling; cancellation is job-scoped, not descendant-cascading; audit events do not identify a delegator/delegate or dependency.

**Missing:** versioned registry, stable agent IDs, agent lifecycle/configuration, per-agent capabilities, parent/child graph, dependency management, delegation protocol, aggregation contract, cycle/depth/count bounds, delegation-bound approval, explicit shared/private context grants, and per-agent UI activity.

## Recommended target

Use versioned server-side agent definitions and persisted execution instances. A definition contains stable ID, metadata, capabilities referencing known ToolRegistry IDs, provider/model allowlist, privacy ceiling, typed input/output versions, execution budgets, resource class and enabled state. A definition is not a security principal and does not grant permissions by itself. Persist the version used by every run.

Persist parent/child tasks and delegation edges with owner, agent ID/version, dependency/status, idempotency key, effective capability snapshot/hash, context grant references, bounded result and timestamps. Enqueue the edge/event before child execution. Route all delegation through one service; agents cannot directly enqueue arbitrary jobs or call each other.

Initially execute children sequentially on the existing worker. Persist the parent in a dependency-wait state rather than holding a request or DB transaction open. Start with shallow depth (recommended maximum 2) and a small configurable child count. Add parallel fan-out only after resource admission and contention are measured.

Lifecycle: validate current parent owner/fence and budgets; resolve enabled registry ID/version; compute permission intersection; create a typed, minimized context projection; atomically create child/edge/job and audit event; execute through existing orchestrator/tool/security/fencing path; persist bounded child result as untrusted data; resume/aggregate parent after dependencies; cascade cancellation through bounded CAS-protected batches.

## Security and context boundaries

`effective_capabilities = owner_grant ∩ parent_effective_capabilities ∩ child_definition_capabilities ∩ current_global_policy`.

The intersection must be recomputed where mutable policy matters and enforced in `ToolRegistry` in addition to SecurityAuthority. Child output is untrusted data and cannot alter policy, schemas, registry entries or tool arguments without normal validation and authorization. No agent identity supplied by a prompt or request is authoritative; resolve it from persisted registry state.

Current approvals bind owner/task/step plus exact action/resource/payload, but do not bind a delegation chain or agent-definition version. Future approvals must bind parent run, child run/task, definition version, step and exact operation. A parent's approval cannot blanket-authorize unspecified child actions.

Child context is deny-by-default: pass typed input only. Conversation history, private memory, tool history, screenshots and credentials require explicit, audited context grants. Child results remain untrusted. Shared memory writes must be a separate authorized action. Parent privacy is inherited; a child cannot turn local-only/private work into cloud-eligible work.

The current router can fall back from local Ollama to configured cloud for `auto` requests, including the present planner call. Delegated runs need a persisted route ceiling, with no silent privacy relaxation. Record provider/model selection without logging secrets or full sensitive prompts. Do not download models or add providers in this phase.

Emergency Stop remains global and applies to all descendants. Parent cancellation must stop new child creation, cancel queued descendants, request cooperative cancellation for running descendants, and prevent stale completion writes. Already-started OS/provider side effects cannot be rolled back. Daily limits and exact approval checks remain in the central SecurityAuthority path.

## SQLite and hardware

SQLite is sufficient for one local backend process, bounded sequential delegation, short transactions and CAS-protected transitions. Add graph indexes and uniqueness constraints for idempotency/active child work. Current leases are not a distributed multi-host coordination system. Do not add Redis/Celery absent a concrete multi-host, contention or queue-throughput requirement.

The evaluated system is a 16 GB RAM Windows laptop with an Intel i5-10210U, integrated graphics and existing Ollama model. Keep one inference slot and sequential children initially. Parallel model requests may increase RAM pressure, Ollama contention and tail latency. Tool-only parallelism can be evaluated separately. Model selection must use installed/configured allowlists, and provider failure must be surfaced or fall back only within policy.

## UX

Extend the current task panel after backend contracts are approved: parent goal/status; child agent name/version; dependency and progress; safe result/error summary; privacy/provider indicator; approval detail tied to child step; and parent/child cancellation. Show waiting, blocked, partial, failed and succeeded distinctly. Keep current single-task UX compatible; do not render a proposed delegation as a completed action.

## Proposed phases

1. **P2.2.4.1:** This audit.
2. **P2.2.4.2:** Owner/identity/data-boundary design and migration review. No child execution.
3. **P2.2.4.3:** Agent registry and typed definition validation; still no delegation.
4. **P2.2.4.4:** Sequential parent/child graph, idempotent enqueue, depth/count/cycle bounds, restart-safe dependency progression and audit events.
5. **P2.2.4.5:** Capability intersection, child-bound approvals, context grants, privacy inheritance, cancellation/Emergency Stop propagation and adversarial tests.
6. **P2.2.4.6:** UI progress/approval/cancel flows, migration verification and readiness review.
7. **Later, separately gated:** Bounded parallelism after hardware and SQLite contention measurements.

## Test and migration strategy

Use isolated SQLite databases and mocked providers/tools. Seed current AgentTask, BackgroundJob, ApprovalRequest, Conversation and Memory records before migration. Verify IDs/content/status preservation, explicit singleton-owner attribution, indexes, rollback and old API compatibility. Do not infer multiple owners from legacy rows.

Test registry/version validation and spoofing; owner/capability intersection; child escalation; cycle/depth/count; duplicate enqueue; restart/dependency resume; cross-owner and cross-child approval reuse; cancellation and Emergency Stop races; stale fencing; private-memory/context isolation; prompt injection in child outputs; cloud fallback restrictions; provider failures; SQLite contention; queue bounds; and audit provenance. Preserve the synchronous execute route and existing `agent_task_execution` payload semantics.

## Decision

The next authorized phase should be a design review of owner semantics and schema/API migration before implementation. Keep existing single-agent behavior and P2.2 security controls intact. No application code was changed in this audit.
