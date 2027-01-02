# ORBIT M3.2 — Intelligent Task Decomposition

## Scope and boundary

M3.2 adds bounded decomposition to the existing authenticated `/api/v1/agent/plan` flow. It persists an owner-scoped **proposed plan** on the root `AgentTask`. It does not create child AgentTasks, delegation requests/edges, BackgroundJobs, AgentExecutions, or any runnable child work. No delegation admission API or execution path was added. Existing M1–M2 authorization remains required before any future child admission or execution.

## Architecture

- `should_decompose` uses deterministic, bounded signals (multiple listed items, sequencing terms/semicolons, or a long request with multiple action markers). Requests outside those signals continue through the existing M3.1 single-task planner.
- For complex requests the existing `IntelligenceRouter` receives a structured decomposition prompt using the root agent's provider preference and privacy ceiling. The model cannot nominate agent IDs or tool arguments.
- `ProposedTask` strictly validates the response. A plan has 2-5 items; descriptions and expected outputs are bounded; capabilities and task types are closed sets. Unknown/duplicate IDs or dependencies, self-dependencies, cycles, unsupported capabilities, extra fields, malformed JSON, and credential-like task strings are rejected.
- A stable Kahn traversal produces one topological sequence. Input order breaks ties among ready nodes; dependencies always precede dependents. No parallel order is emitted.
- Every item is routed through M3.1 with the root's effective capabilities, provider preference and privacy ceiling as parent ceilings. This prevents a subtask assignment from exceeding its root. Each selected ID/version/fingerprint and effective permission snapshot is recorded. Child definition pins are written in the same outer database transaction as root task persistence.
- Subtask IDs are deterministic UUID5 values scoped by owner, root task ID and model-provided item ID. The canonical plan manifest has a SHA-256 fingerprint. `AgentTask` stores status `proposed`, JSON and fingerprint; older rows migrate additively to `not_required`/empty defaults.
- If decomposition routing fails, the SQLite session is rolled back and the API returns a clear validation/routing error. If root task persistence fails, newly staged subtask definition pins roll back with it.

## Security and lifecycle

- SecurityAuthority and Emergency Stop are checked by the existing `AgentOrchestrator.plan` path before provider planning. The same root privacy ceiling is supplied to both planning calls and to each M3.1 subtask route.
- Model-proposed capabilities are validated against the registry's known capability set, then intersected with the root's actual effective capabilities. ToolRegistry, approval binding and policy enforcement remain authoritative at any later dispatch.
- Owner and root task identity are stored in the plan; existing AgentTask reads remain owner-filtered. Plans contain no child execution identity because no child execution is created.
- A plan marked `proposed` is informational/planning state only. This phase does not interpret it as approval. It does not admit, claim, authorize, or execute children, and does not resume a parent.

## Tests

Focused tests cover simple-versus-complex classification, valid multi-agent decomposition, stable IDs/fingerprint, topological order, unknown dependencies, cycles, duplicate IDs, task-count cap, unknown capabilities, credential-like content, root capability ceiling, stale registry fingerprint, privacy propagation, owner isolation, no child records, Emergency Stop, no decomposition call for simple requests, and transaction rollback after injected root-task persistence failure.

Focused command (run from `backend`):

```powershell
$env:ORBIT_DATABASE_URL = 'sqlite:///' + (Join-Path $env:TEMP 'orbit-m32-focused-final.db').Replace('\','/')
python -m pytest -q -p no:cacheprovider --basetemp (Join-Path $env:TEMP 'orbit-m32-focused-final') tests/test_agent_decomposition.py tests/test_agent_routing.py tests/test_agent_registry.py tests/test_api.py::test_agent_plan_approval_and_execute
```

Focused result: **39 passed in 8.89s**. Full backend suite: **319 passed in 120.72s**, normal pytest exit code **0**. `git diff --check`: **passed**.

## Limitations and next gate

- Complexity detection is heuristic and can miss a complex request or split a request that a user considers atomic.
- The provider generates proposed task text and dependencies; deterministic validation ensures shape, bounds, routing and dependency integrity, but does not establish semantic completeness or correctness.
- Actual execution of decomposition items is not implemented. No approval UI or API for accepting an entire proposed DAG is added. A later milestone must define explicit owner authorization, revalidate all registry/privacy/permission snapshots, and dispatch only one dependency-ready task at a time through existing M1–M2 gates.
- Provider health is not probed during routing. Existing local-first provider fallback rules still govern inference.
- No production readiness or model-quality claim is made.
