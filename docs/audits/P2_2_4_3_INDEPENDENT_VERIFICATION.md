# P2.2.4.3 — Independent Agent Registry & Ownership Verification

**Review type:** Read-only source and regression review. No application source, schema, dependency, or production database was changed. **Recommendation:** Conditional approval of the P2.2.4.2 single-owner identity foundation; delegation remains gated on the medium findings below.

## Verification methodology

- Read the P2.2.4.1 architecture audit, security review, architecture proposal, and P2.2.4.2 implementation report.
- Inspected registry, orchestrator, ToolRegistry, auth middleware, agent/chat/memory/security APIs, conversation and memory services, job service/worker, SQLAlchemy entities, SQLite initialization, and the registry/API tests.
- Inspected the dirty worktree before review. It contains uncommitted earlier P2.2 files as well as P2.2.4.2 files. No files were reverted, staged, or committed.
- Ran the complete backend suite against pytest temporary databases. Also ran a disposable partially migrated SQLite probe; no production database was opened.
- Ran desktop tests, TypeScript, and production build. The initial Vitest invocation failed while esbuild tried to inspect a parent directory outside the workspace; rerunning with Vite's `--configLoader runner` succeeded.

## Registry integrity

`backend/app/agents/registry.py` is an immutable, code-defined registry. IDs are validated against a stable lowercase identifier pattern; duplicate `(agent_id, version)` entries, unknown capabilities/categories, invalid provider preferences/model identifiers, and non-`none` context access are rejected. There is no runtime mutation endpoint. `resolve()` rejects unknown IDs and disabled definitions; task execution resolves the exact persisted version. `POST /api/v1/agent/plan` may choose an ID from the controlled registry but cannot provide an execution ID, owner, or registry version. An unknown ID fails with a conflict response. Disabled definitions cannot begin a nonterminal task execution.

Provider preferences pass through `intersect_agent_permissions()`. A child `cloud` preference under an `auto` parent remains `auto`, and any `local` parent or child makes the effective preference local. The existing router still enforces private requests as local. The registry therefore does not provide a route around the router's existing rules. The current default agent uses `auto`, which intentionally retains the pre-existing local-first/cloud-fallback behavior for planning.

**M-01 — Definition contents are not pinned to a content fingerprint (medium).** A task records `(agent_id, registry_version)`, and execution resolves that pair. The registry validates duplicate IDs/versions within one process, but it cannot detect a later code change that reuses the same integer version with different capabilities/provider/model settings. Such a release would cause an old planned task to resolve new contents under the same recorded version. This is a release-discipline limitation, not a runtime request spoofing path.

**Required before delegation:** make definition versions immutable across releases, preferably by persisting and checking a canonical definition hash (or by adding a CI/release check that rejects changed contents under an existing ID/version). Retain old definitions for tasks that reference them or fail closed with an explicit migration path.

## Execution identity

`AgentOrchestrator.execute()` loads the owner-scoped task, resolves its persisted agent ID/version, reserves the task, and then creates a server-generated `AgentExecution` row. The row includes owner, agent ID/version, nullable parent execution ID, task ID, optional job ID, lifecycle state, and timestamps. The task's latest execution pointer is set in the same ORM unit of work. The execution identity is passed to `ToolRegistry.execute()` as an internal `AgentExecutionContext`; request schemas do not accept caller-provided identity fields.

The worker accepts a task ID and approval IDs in its validated job payload, obtains the owner from the claimed job fence, and calls the same owner-scoped orchestrator. It does not accept or replace an agent ID/version. Synchronous and background paths therefore use the identity stored on the task. `parent_execution_id` is `NULL` for current root executions; no child execution path exists.

**L-01 — Tool audit rows are not correlated to an AgentExecution (low).** Agent identity is persisted at run level, but `ToolExecution` has no execution ID, agent ID, or owner field. The tool still passes through SecurityAuthority, approval checks, the execution fence, and append-only logging, but an operator cannot directly join each tool record to the exact agent execution. Add explicit correlation before delegated execution is introduced.

## Ownership and IDOR assessment

The current product/auth contract is single-owner. `stable_owner_id()` maps token/loopback authentication labels to the stable singleton key `owner`; it does not persist token material. `main.py` applies `require_owner_auth` to `/api/v1` with only the documented health and pairing-verification exceptions. Agent plan requests, job requests, and approval requests do not accept an owner field.

The inspected paths scope reads and mutations:

- Agent tasks and execution history: `AgentOrchestrator.list_tasks/get_task/list_executions()` filter by owner; task execution also fetches through the owner filter.
- Jobs: API list/get/cancel and `JobService` enqueue/list/get/cancel are owner-scoped. Enqueue checks that the referenced task belongs to that owner. The worker carries the claimed job owner into orchestration.
- Conversations: `ConversationService` scopes list/get/delete/chat by owner; a foreign conversation ID is not opened as a new conversation.
- Memories: `MemoryService` scopes list/get/update/delete/retrieval/upsert uniqueness by owner. A known foreign-owner source conversation is rejected as memory provenance.
- Approvals: list and decision paths filter by owner; task-bound creation checks task owner and exact task/step/action/resource/payload; execution consumes the matching owner/task/step binding.

The public API derives owner from authentication. Service constructors retain `owner_id="owner"` defaults for backwards-compatible direct single-owner calls. Those defaults would be unsafe if ORBIT later introduced multiple principals without changing every internal call site; they are not a multi-tenant boundary. The singleton design is explicit and must not be represented as multi-user isolation.

No request-level owner spoof or cross-owner reference path was found in the inspected agent/conversation/memory/job/approval APIs. The test suite includes distinct owner rows and checks service-level isolation, but does not simulate two independently authenticated principals because current auth deliberately has one owner.

## Migration safety

`init_db()` uses additive SQLite columns with singleton-owner defaults, fills only null/blank owner values, and backfills legacy tasks to `orbit.generalist` version 1. The memory uniqueness index is replaced with an owner-scoped index. Repeated initialization is guarded by schema introspection and `IF NOT EXISTS` index creation.

Results:

- The registry test seeds representative pre-change conversation, memory, and task tables, runs initialization twice, and checks retained IDs/content/status and owner/agent/version backfill.
- An independent disposable partially migrated database had `owner_id` already present and other new task columns missing. Two `init_db()` calls preserved conversation/memory/task payloads and completed the task identity backfill: **passed**.
- No production database was modified.

The new execution table is created by SQLAlchemy metadata and has no legacy rows to backfill. Agent execution parent/task/job references are indexed but are not declared as foreign keys. This keeps SQLite migration simple, but referential integrity is enforced in services rather than by database constraints. The migration is safe for the documented singleton history; it is not a way to infer multiple owners from legacy data.

## Permission and privacy boundaries

`ToolRegistry.execute()` checks the supplied agent category ceiling before dispatch, then calls the existing `SecurityAuthority` for tool authorization, approval, daily limits, and Emergency Stop. For actual agent execution, the orchestrator passes the execution fence and agent context to each tool call. User-facing direct tool execution is an owner operation and is not represented as an agent execution. Registry categories are ceilings, not grants.

`AgentDefinition.context_access` is restricted to `none`; planning receives the submitted objective and the current tool catalogue, not conversation history or memory search results. Context and memory IDs are not accepted as agent-plan inputs. Conversation privacy remains enforced by `ConversationService` and the router.

**M-02 — Agent planning has no explicit local-only privacy flag (medium, known routing limitation).** The default agent is `auto`, and the existing router may send a planning objective to configured cloud inference after local failure. No private conversation is implicitly attached, and this behavior was documented in P2.2.4.2, so this review found no new private-chat leak or registry bypass. Still, an owner can include sensitive material in the objective and there is no per-request privacy choice on `AgentPlanRequest`.

**Required before context-bearing delegation:** persist a route/privacy ceiling per run, default sensitive/private work to local-only, and make child routing the intersection of parent and child policy. Do not rely on prompt text or a registry label as privacy enforcement.

## Compatibility and test quality

The existing synchronous task path and background worker both exercise the same orchestrator. `test_agent_registry.py` covers exact version persistence, disabled/invalid definitions, capability intersection, dispatch denial, owner-scoped service reads, synchronous and worker identity persistence, Emergency Stop status, and legacy migration. Existing API tests exercise task planning/approval/execution and job endpoints. The tests use disposable SQLite databases and monkeypatch external dispatch where needed; no live AI provider or consequential external operation is required.

Desktop interfaces expose the agent identity fields but do not implement delegation or parallel progress. No API schema accepts parent/child execution creation.

## Test results

- Backend: **124 passed** in 74.91 seconds. Pytest emitted one cache-write permission warning; test execution completed successfully.
- Desktop: **18 passed across 3 files**. Command: `npm.cmd test -- --run --configLoader runner`.
- TypeScript: **passed** with `npm.cmd exec tsc -- --noEmit`.
- Production frontend build: **passed** with `npm.cmd run build -- --configLoader runner`.
- Disposable partial migration probe: **passed**.
- `git diff --check`: run after report/status updates; result recorded in final response.

## Severity summary and recommendation

| Severity | Finding | Disposition |
|---|---|---|
| Critical | None found in the reviewed P2.2.4.2 paths. | — |
| High | None found in the reviewed P2.2.4.2 paths. | — |
| Medium | M-01: registry content can be changed while reusing the same ID/version across releases. | Resolve before delegation; keep historical definitions stable. |
| Medium | M-02: `auto` planning can fall back to cloud and has no explicit local-only request flag. | Known limitation; establish persisted privacy ceilings before context-bearing delegation. |
| Low | L-01: tool audit rows do not carry AgentExecution correlation fields. | Add correlation before delegation if per-step attribution is required. |

**Approval recommendation:** conditionally approve P2.2.4.2 as a controlled, single-owner, single-agent identity/ownership foundation. Its inspected APIs, ownership filters, execution identity propagation, migration behavior, and existing authorization chain are consistent with this scope. Do not treat it as multi-user isolation or approve child delegation yet. Before delegation, close M-01, define the local/cloud privacy ceiling required by M-02, and add per-tool execution correlation if the delegation audit contract requires it. No P2.2.4.4 work was started.
