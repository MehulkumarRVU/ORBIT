# P2.2.4.2 — Agent Registry, Identity & Ownership Foundation

**Status:** Implemented and tested; awaiting independent review. Delegation and parallel execution were not implemented. No commit or push was made.

## Registry architecture

Added `backend/app/agents/registry.py` with an immutable, code-defined `AgentRegistry` and one built-in profile, `orbit.generalist` version 1. Definitions validate stable lowercase IDs, display name, description, role, positive version, immutable known capability declarations, known tool categories, provider preference, model identifier, enabled state and deny-by-default context access. Registry resolution supports exact historical versions and latest-version selection; disabled and unknown definitions fail closed. There is no runtime agent-creation API.

`AgentDefinition` records declared capabilities, allowed tool categories, provider preference/model, enabled state and version. These declarations are ceilings. `intersect_agent_permissions` reduces the child capability/category set against its parent's set and keeps local-only routing when either side requires local. Root planning starts from the current known-capability ceiling. This is not a grant: `ToolRegistry` still calls `SecurityAuthority`, enforces Emergency Stop, approval and DailyPolicyLimit behavior, and only dispatches its existing allowlisted tools.

The authenticated `GET /api/v1/agent/registry` endpoint lists enabled definitions. `POST /api/v1/agent/plan` accepts a stable agent ID and persists the resolved agent ID/version in the task. Planner tool choices are filtered by the effective category ceiling, and runtime dispatch checks that category again in `ToolRegistry`.

## Execution identity

Added `AgentExecution` in `backend/app/models/entities.py`. Each actual reserved synchronous or background run gets a server-generated execution ID and persisted owner ID, agent ID, registry version, nullable future parent execution ID, task ID, optional background job ID, lifecycle state and safe error classification. `AgentTask.last_execution_id` points to the latest run. Task responses include owner, agent, registry version and latest execution ID; authenticated `GET /api/v1/agent/tasks/{task_id}/executions` returns owner-scoped run records.

Request fields cannot supply or override an execution ID, owner ID, registry version or parent identity. The current single-agent root writes `parent_execution_id = NULL`; future parent identity requires a separate authorized delegation design. Emergency Stop marks running execution records cancelled. Job/task lease recovery marks matching abandoned execution records failed/cancelled using current task/owner and state predicates.

## Ownership and migration

Added explicit `owner_id` to `AgentTask`, `Conversation` and `Memory`. New ORM records default to the existing stable non-secret singleton key `owner`. `stable_owner_id` maps authenticated token/loopback labels to that constant; authentication evidence and API token material are not stored as a tenant identity. No multi-user auth was introduced.

`init_db` performs additive SQLite migrations. Existing AgentTask, Conversation and Memory rows with no owner are backfilled to `owner`, consistent with the existing product contract that these tables predate and never represented multiple owners. Existing task rows receive the built-in `orbit.generalist` version 1 identity. IDs, content, messages, task status, memory privacy and provenance are preserved. The memory keyed-uniqueness index is migrated to include owner ID; owner indexes are created. Startup is idempotent and was tested twice against a hand-built pre-change schema.

Service and API access now filters AgentTask, Conversation, Memory and ApprovalRequest records by the stable owner. Job enqueue also verifies that the referenced task belongs to the job owner. Existing direct service constructors retain `owner` defaults for current single-owner compatibility. A foreign-owner conversation ID returns not-found rather than opening a new conversation. Memory provenance rejects a source conversation owned by someone else.

## Privacy and memory boundary

The built-in definition and execution context declare `context_access="none"`. Current agent planning receives its explicit objective and tool catalogue only; it does not retrieve conversation history or persistent memory. No context-grant system or cross-agent memory access was added. Private conversation behavior and local routing in `ConversationService` remain unchanged. Agent planning retains the existing `auto` provider preference; because the current router may fall back to configured cloud for auto requests, this phase does not claim that agent objectives are always local. A future explicit per-run privacy policy remains required before delegation/context sharing.

## Tests and verification

Added `backend/tests/test_agent_registry.py` for registry validation and version lookup, disabled-agent rejection, permission intersection/provider privacy ceiling, tool-category denial at ToolRegistry, persisted registry version/provider preference, singleton identity mapping, owner-scoped task/conversation/memory access, synchronous and background execution identity, Emergency Stop execution status, and migration/backfill preservation.

- Backend full suite: **124 passed** (`python -m pytest -q -p no:cacheprovider --basetemp=.p2242-full2`). An initial full run had 123 pass and one table-inventory assertion failure because the expected list did not include the new `agent_executions` table; the assertion was updated and the complete rerun passed.
- Desktop: **18 passed across 3 files**.
- TypeScript: **passed** (`npx.cmd tsc --noEmit`).
- Production frontend build: **passed** (`npm.cmd run build -- --configLoader runner`).
- `git diff --check`: run after documentation updates; result recorded in final report.
- No external provider/tool effects or production database were used. Migration tests use disposable SQLite databases.

## Remaining risks and limits

- The stable owner helper intentionally maps every authenticated actor to one owner. Multi-user auth/tenant isolation remains out of scope.
- Legacy backfill is safe only under the established single-owner history. It must not be reused as a multi-owner migration without an explicit data attribution plan.
- Registry definitions are controlled in code; changing or disabling definitions requires a code update/restart. This is intentionally not a dynamic administrative registry.
- Agent capability categories are maximum dispatch ceilings, not independent permissions. Existing SecurityAuthority remains decisive for each tool operation.
- Agent context grants, delegation graph, child identity, parent permission propagation, aggregation, parent-child cancellation and parallel execution are absent.
- `parent_execution_id` is persisted as nullable foundation only. There is no code path that creates child execution.
- Agent planner preference remains `auto`, retaining current cloud fallback behavior when configured. Private chat privacy rules do not imply agent-plan local-only behavior.
- Existing execution records are status rows, not tamper-proof audit events; database-file administrators remain outside SQLite trigger protection.

**Gate:** Stop for independent review. Do not begin P2.2.4.3 until approved.
