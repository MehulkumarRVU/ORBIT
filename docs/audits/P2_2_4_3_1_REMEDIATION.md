# P2.2.4.3.1 — Registry Immutability, Privacy Ceilings & Execution Audit Traceability

**Status:** Implemented and verified. This phase is limited to the three P2.2.4.3 findings. No delegation, child jobs, parallel agent execution, or P2.2.4.4 work was added. No changes were staged, committed, or pushed.

## 1. Registry definition/version integrity

`AgentDefinition` now has a canonical serialization covering the fingerprint schema version, stable agent ID, display name, description, role, sorted capabilities, sorted tool-category ceilings, provider preference, preferred model, enabled state, explicit registry version, and context access mode. SHA-256 over canonical UTF-8 JSON is the definition fingerprint.

`agent_definition_versions` stores the exact canonical definition JSON and fingerprint under a composite `(agent_id, version)` primary key. `pin_definition_version()` inserts the first observed definition and compares all subsequent uses to the pinned row. A changed definition under a reused version raises a permission error; a changed definition must have a new explicit version. SQLite triggers reject update and delete of pinned rows. Plans persist the fingerprint, and each AgentExecution persists the same fingerprint. Execution resolves the exact task ID/version and rejects missing or mismatched fingerprints before task reservation or tool dispatch. Older tasks continue to resolve only if their exact old definition is still in the controlled registry and matches the pinned record.

**Legacy compatibility:** existing tasks receive additive `definition_fingerprint=''` and `privacy_ceiling='local_only'` columns. Their original definition cannot be reconstructed safely, so they remain readable/listable but cannot execute until explicitly re-planned under a known registry version. No historical fingerprint is fabricated. Existing execution rows receive blank fingerprints and remain historical rows; no audit relationship is inferred.

## 2. Persisted privacy ceilings and provider boundary

Privacy ceilings are `local_only` or `cloud_allowed`. New AgentPlanRequest values default to `local_only`; owners can explicitly choose `cloud_allowed`. The selected effective ceiling is stored on AgentTask and copied onto AgentExecution. A definition declaring local inference narrows a cloud-allowed parent to local-only. `intersect_privacy_ceilings()` rejects unknown/missing values and never widens local-only to cloud-allowed.

`IntelligenceRouter.generate()` enforces the ceiling at actual provider dispatch. `local_only` overrides explicit cloud preference and prevents `auto` fallback after local provider failure. Private conversation context continues to force local routing regardless of a requested ceiling. Missing/unknown router metadata raises before provider invocation. Existing conversation and productivity-hub callers now pass their existing policy explicitly: private/local-preference chat is local-only; ordinary existing routes retain their prior cloud-eligible behavior. Agent planning persists its ceiling and passes it to the router.

Context access remains `none`. No conversation, memory, screenshot, or cross-agent context grant exists. The privacy intersection helper is a foundation only; there is no child execution path in this phase.

## 3. ToolExecution linkage

`ToolExecution.agent_execution_id` is nullable and references `agent_executions.id` with `ON DELETE SET NULL`, with an index. `ToolRegistry` accepts linkage only through the internal AgentExecutionContext and validates owner, agent ID, registry version, fingerprint, privacy ceiling, task ID, latest execution pointer, running state, context denial, and tool category ceiling against persisted rows before using the ID. The API request schema has no agent execution link field; an attempted payload field is ignored by Pydantic's existing request contract and cannot set the column.

Every tool record made during an active synchronous or background agent run receives the validated execution ID, including security-denied, category-denied, fence-denied, failed, and successful attempts. Existing direct user tool calls remain unlinked. Legacy rows are preserved with NULL links. The existing append-only update/delete triggers remain in force.

## Migration behavior

The SQLite initialization adds task fingerprint/privacy columns, execution fingerprint/privacy columns, and nullable ToolExecution foreign-key linkage/index. SQLAlchemy metadata creates the immutable definition-version table, then initialization creates update/delete denial triggers. New tables/indexes are idempotent. Existing tool audit rows are left NULL rather than assigned fabricated identities. Existing tasks default to local-only and blank fingerprint, which fails closed at execution.

Migration and compatibility tests use disposable SQLite files, including a legacy table probe containing an existing tool audit and execution row. The probe ran initialization twice, verified the audit row remained unchanged and unlinked, confirmed the foreign key, and confirmed an invalid execution reference is rejected.

## Tests and verification

Added or extended tests cover:

- Stable fingerprint determinism and fields; same-version content mutation rejection; explicit new-version acceptance; missing exact version and disabled definition rejection; old-version task execution.
- Legacy planned task without fingerprint and malformed privacy ceiling fail before dispatch.
- Provider-boundary local-only behavior when local inference fails, private request override, explicit cloud-eligible behavior, and rejection of missing/unknown privacy metadata.
- Permission ceiling, tool category deny, and denial/failure/success tool audit linkage.
- Synchronous and worker AgentExecution fingerprint/privacy identity and linked tool records.
- Additive migration preserves historical tool rows and does not fabricate linkage; foreign-key behavior verified.

Results:

- Full backend suite: **131 passed**.
- Focused registry suite: **14 tests added/extended**; included in the full backend run.
- Desktop suite: **18 passed across 3 files**.
- TypeScript check: **passed**.
- Production frontend build: **passed**.
- `git diff --check`: **passed** (Git also printed existing LF/CRLF conversion warnings).
- Pytest reported a non-fatal cache-write permission warning in this environment. No production database or external provider was used.

## Limitations and residual risks

- Registry fingerprints prove consistency with the first pinned version row in this local database; a database administrator can still alter both data and SQLite schema/triggers. This is integrity protection against accidental code-version reuse, not a cryptographic tamper-proof registry.
- Existing plans with no fingerprint fail closed and require re-planning. The migration does not infer what historical definition was used.
- `cloud_allowed` is an explicit owner-selected ceiling, not a claim that cloud is available. Local-first routing remains; cloud fallback is possible only inside that explicit ceiling and existing provider configuration.
- Existing general chat and hub flows keep their pre-existing route/privacy behavior. Private chat remains local-only. No broader context sharing was introduced.
- AgentExecution is a lifecycle row and ToolExecution linkage improves correlation, but this is not a signed audit chain.
- Single-owner, single-process SQLite scope remains. No delegation or parallelism exists.

**Gate:** Await independent review of this remediation. P2.2.4.4 is not authorized by this phase and must not start before explicit approval.
