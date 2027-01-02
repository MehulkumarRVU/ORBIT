# P2.2.4.7 M3.1 — Intelligent Agent Specialization and Routing

## Scope

M3.1 adds deterministic routing for top-level agent planning. It does not add delegation admission, public delegation APIs, child execution, parallel inference, context grants, or unrestricted recursive delegation. Existing M2.1–M2.5 behavior remains in place.

## Architecture findings

- `AgentRegistry` is code-defined, versioned, validated, and has no runtime mutation API. `AgentDefinitionVersion` pins immutable fingerprints. The ordinary planner previously selected the generalist directly.
- `AgentOrchestrator.plan` owns planning, provider dispatch, task persistence, and SecurityAuthority checks. ToolRegistry still owns dispatch authorization and tool-category enforcement.
- M2 child admission is based on explicit registered child IDs and pinned definitions. M3.1 does not replace that admission policy or dynamically choose a child for a delegation request. Specialist definitions have no child allowlist.
- The deployment has one sequential worker. Routing therefore treats an agent as available when its latest registry definition is enabled and its immutable fingerprint is not in conflict. Provider health and live load are not probed.

## Implementation

- Added `task_specializations` metadata with a closed set (`coding`, `research`, `desktop`) to `AgentDefinition`. The metadata participates in SHA-256 fingerprints when nonempty. Empty metadata is omitted from the canonical payload to preserve fingerprints for existing definitions.
- Added local-first `orbit.developer`, `orbit.researcher`, and `orbit.desktop` definitions. Their tool-category capabilities are narrower than the generalist. They do not gain child delegation permissions.
- Added `app.agents.routing`: explicit task types, bounded deterministic keyword classification, required capability checks, latest-definition availability checks, immutable fingerprint conflict checks, effective capability/privacy intersection, deterministic specialist ordering, and a verified generalist fallback. Ambiguous text resolves to the generalist. An explicit agent request that is unavailable or ineligible is rejected without fallback.
- Planning persists selected agent ID/version/fingerprint and privacy as before, plus resolved task type, explanation, and rejected candidate reasons. The API exposes specialization metadata and accepts `task_type` plus up to 12 required known capabilities.
- Three additive `agent_tasks` columns use `legacy`/empty defaults for preexisting rows. No new dependency or schema service was introduced.

## Security and compatibility

- A fallback candidate goes through the same capability, definition-version, enabled-state, and privacy checks as a specialist. Fallback cannot satisfy a missing task capability by itself.
- `local_only` is passed into the existing inference router at dispatch. A cloud-preferring definition is reduced to `auto` under the current permission intersection and remains under `local_only`; cloud fallback is not authorized by routing. Provider failure is still handled by the existing router.
- SecurityAuthority still authorizes `agent_runtime`; Emergency Stop and existing policy checks are unchanged. ToolRegistry continues enforcing tool categories and approval gates. Owner identity remains derived by the authenticated API. Agent context access remains `none`.
- Definition fingerprints include specialization, so changing specialization without incrementing the explicit definition version is rejected when the version has already been pinned. Existing empty-metadata fingerprints remain compatible.
- Delegation admission continues to consume explicitly requested, version-pinned registered children. This phase does not route a new child or bypass the parent allowlist. Existing admission, claim, authorization, execution, resume, cancellation, and fencing paths are unchanged.

## Tests

Focused coverage exercises deterministic coding-agent choice, ambiguous fallback, disabled specialists, explicit-agent rejection, fallback capability failure, invalid specialization and capability metadata, malformed privacy, cloud-preferred agent under `local_only`, pinned-fingerprint mismatch, persisted routing explanation, provider-boundary privacy options, and legacy task-column defaults.

Commands use a disposable SQLite file and writable `%TEMP%` pytest paths:

```powershell
python -m pytest -q -p no:cacheprovider --basetemp $env:TEMP\orbit-m31-focused-recheck tests/test_agent_routing.py tests/test_agent_registry.py tests/test_api.py::test_sync_agent_endpoint_completes_real_task_with_mocked_dispatch
python -m pytest -q --basetemp $base -o "cache_dir=$cache"
git diff --check
```

Results: focused routing/registry/API selection **22 passed**. The first full run found one compatibility failure because the API registry list no longer placed the established generalist first; ordering was adjusted to keep the generalist first and the focused check passed. Final full backend suite: **302 passed in 130.30 seconds**, normal pytest exit code **0**. `git diff --check`: **passed**.

## Remaining limitations

- Classification is a small English keyword map, not semantic intent understanding. Ambiguous/unsupported objectives route to the generalist; users can provide an explicit task type or capability requirement.
- Availability does not measure provider health or queue load. The existing router handles provider failure under the persisted privacy ceiling.
- Task planning remains an API path and is not a scheduling system. No per-agent concurrency control was added; inference remains subject to existing application behavior, while background job execution remains sequential.
- No child-agent selection, context sharing, public delegation API, or expanded delegation permissions were added. Existing M2 single-process SQLite and external-side-effect limitations still apply.
- Automated tests do not establish production quality or model specialization quality. No live external tool side effect was used for routing verification.
