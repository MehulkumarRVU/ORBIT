# P2.2.4.3.1 — Independent Security & Data Integrity Verification

**Review mode:** Read-only. No source, test, schema, migration, or dependency file was modified during this review. Only this report and the requested status entry were added. No staging, commit, or push occurred.

## Verdict

**CONDITIONAL APPROVAL** for the single-owner/single-process scope. No critical or high-severity finding was confirmed. One low-severity foreign-key/append-only behavior mismatch remains. It does not block current agent execution or bounded delegation while AgentExecution records are retained, but it blocks any future automatic pruning/deletion of execution rows until the FK action is aligned with append-only retention.

## Method and scope

Reviewed the P2.2.4.3.1 remediation report and the implementation in:

- `backend/app/agents/registry.py`
- `backend/app/agents/orchestrator.py`
- `backend/app/models/entities.py`
- `backend/app/core/database.py`
- `backend/app/intelligence/router.py`
- `backend/app/conversation/service.py`
- `backend/app/modules/email_service.py`
- `backend/app/modules/freelance_service.py`
- `backend/app/modules/social_service.py`
- `backend/app/modules/video_service.py`
- `backend/app/tools/registry.py`
- Related API schemas/routes and tests in `backend/tests/test_agent_registry.py`, `test_api.py`, `test_intelligence_reliability.py`, `test_language.py`, `test_jobs.py`, and `test_security_authority.py`.

Inspected the worktree and complete diff before testing. At review start, the only uncommitted paths were the P2.2.4.3.1 implementation/test files and its implementation report/status update; no unrelated earlier P2.2 diff was present. Nothing was staged. No dependencies or package manifests changed. Tests used pytest disposable databases; a separate SQLite probe used a system temporary directory. No production database was opened.

## 1. Registry fingerprint integrity

### Verified behavior

`_definition_payload()` explicitly serializes every field in the current frozen `AgentDefinition`: fingerprint schema, ID, display name, description, role, sorted capabilities, sorted tool categories, provider preference, model preference (including JSON `null`), enabled flag, integer version, and context access. Canonical JSON uses UTF-8, sorted object keys, compact separators, and deterministic list ordering for set-valued fields. No nested arbitrary structures exist in the current definition schema.

Two independent Python process invocations produced the same fingerprint for the same definition: `93afc5a1b840fb07e498815b97131ffa45bcfc1311f6636d2e1fb22db0abdc41`. Tests also exercise a changed role, same-version rejection, a changed definition with a new version, duplicate ID/version rejection, missing version rejection, and execution of an older task against its retained exact version.

`pin_definition_version()` inserts under the `(agent_id, version)` primary key using conflict-do-nothing, then compares both canonical JSON and fingerprint with the stored row. SQLite update/delete triggers prevent normal SQL changes to the ledger. Planning persists the returned fingerprint. Execution resolves the persisted exact agent ID/version and compares the task fingerprint to the currently resolved/pinned definition before reserving the task or dispatching tools. Tool dispatch rechecks the run/task fingerprint identity. Missing legacy fingerprints, mismatches, unknown versions, malformed privacy metadata, and disabled definitions fail closed.

### Coverage and limits

No current security-relevant `AgentDefinition` field is omitted. If new fields are added, the canonical payload must be updated in the same change; the fingerprint schema version is the place to mark canonicalization changes. This is local database integrity against accidental version reuse, not protection against an administrator who can alter/drop SQLite triggers and rows.

Legacy tasks receive blank fingerprints and remain readable. They cannot execute until re-planned under a known registry definition. This correctly avoids claiming historical provenance. Existing execution rows retain blank fingerprints and are not rewritten.

**Finding:** none for fingerprint behavior in the current schema. **Severity:** none.

## 2. Privacy ceilings and inference dispatch

### Verified behavior

Plan request privacy has exactly two accepted values, `local_only` and `cloud_allowed`, and defaults to `local_only`. The effective value is stored on AgentTask and copied onto AgentExecution. Execution re-reads the stored value and rejects unknown values; the execute/job payloads do not contain a privacy override. The agent definition can narrow a parent ceiling to local-only. `context_access` is constrained to `none`; no context-grant API or conversation/memory context injection exists.

All application calls to provider generation route through `IntelligenceRouter` (agent planning, conversations, and productivity modules). The router rejects missing/invalid ceiling values before provider selection. `local_only` overrides an explicit cloud preference to local and prevents the local-failure `auto` fallback condition from being met. `cloud_allowed` preserves existing local-first/explicit-cloud behavior. Private conversations force local routing even if the caller asks for cloud and even if a cloud-eligible ceiling is supplied. The offline template path catches provider errors; it returns static text and does not attempt another provider.

Synchronous and background task execution share the same AgentOrchestrator and persisted task ceiling. Background execution does not perform a separate inference call during task execution. Any later agent planning request still needs its own persisted ceiling; no child execution exists yet.

### Safe probes and tests

- Unit tests mock local/cloud providers and verify local-only success/private override, no cloud call under an explicit cloud preference for private data, cloud-eligible behavior, and no cloud fallback when local inference raises under local-only.
- Missing (`None`) and unknown ceiling values raise before dispatch.
- API test verifies default-local persistence, explicit `cloud_allowed` persistence, and a `422` for an unknown request value.
- Agent sync/background tests verify the same persisted ceiling is copied to AgentExecution.
- Synchronous and worker tests route tools through the same orchestration state; inference itself occurs in planning, not in the worker.

No provider bypass was found in the app source. No request field can override the ceiling after planning. The plan-time owner can explicitly select cloud-eligible routing; that is an explicit opt-in and not an execution-time widening of an existing plan.

**Finding:** none for local-only provider dispatch in the inspected paths. **Severity:** none. Residual privacy limit: `cloud_allowed` permits the existing configured provider behavior; it does not guarantee availability or impose a new confirmation dialog. Context access remains deny-by-default.

## 3. ToolExecution → AgentExecution linkage

`ToolExecution.agent_execution_id` is nullable, indexed, and declared as a foreign key to `agent_executions.id` with `ON DELETE SET NULL`. Existing rows remain NULL. `ToolRegistry` derives the link only from its internal `AgentExecutionContext`; request schemas expose no such field. It checks persisted run owner/agent/version/fingerprint/privacy/task identity and task latest-execution identity before using the ID. It checks the persisted definition ceiling against effective categories. `_record()` remains the common writer and the existing SQLite append-only update/delete triggers remain.

The implementation passes the link through successful dispatch, SecurityAuthority denial, capability denial, execution-fence failure, and handler exception paths whenever the originating execution row is valid. Tests assert synchronous and background success linkage, capability-denied linkage, and handler-failure linkage. An API test supplies a forged `agent_execution_id`; direct tool execution returns an unlinked row, confirming the client cannot choose an execution ID.

### Confirmed low finding: delete action conflicts with append-only trigger

An isolated SQLite probe confirmed the declared foreign key and index. It inserted one run and one linked tool record, then attempted to delete the run. SQLite invoked `ON DELETE SET NULL`, which would update the append-only ToolExecution row; `tool_executions_no_update` rejected that update. Parent deletion failed with `IntegrityError`, and the original link remained intact.

This is fail-safe for audit integrity, and no application path currently deletes AgentExecution records. However, the declared `SET NULL` behavior is not actually available. **L-01 (Low):** align the FK action with append-only retention (for example, restrict parent deletion) or explicitly preserve the current “linked executions are undeletable” contract before adding cleanup/retention behavior. This finding does not block current execution or bounded delegation if execution rows are retained; it blocks any feature that expects to delete/prune linked execution rows.

## 4. Migration and compatibility

`init_db()` creates the new definition-version table via metadata and adds task/execution fingerprint and privacy columns plus nullable audit linkage/index by SQLite column inspection. Repeated initialization is guarded by column checks, primary keys, `IF NOT EXISTS`, and trigger guards. No historical tool link is populated. Legacy task privacy defaults local-only, and fingerprint defaults blank, which is fail-closed at execution.

The suite includes an old-schema probe retaining task/conversation/memory data and a legacy tool audit/execution probe. The latter runs initialization twice, confirms the old tool row remains NULL-linked, checks the FK and index, and rejects a nonexistent execution ID. The additional independent probe verified the delete/append-only interaction above. No migration failure or data loss was reproduced. DDL remains within the existing single-process SQLite deployment model; multi-process/multi-host migration was not evaluated or claimed.

P2.2 job lifecycle coverage remains in the full backend suite, including 250-row bounded recovery, concurrency/CAS, ownership, approval, Emergency Stop, cancellation, lease fencing, and task reservation tests. No job source was changed by P2.2.4.3.1.

## 5. Authorization/privacy regression assessment

The changes continue to route tool operations through ToolRegistry and SecurityAuthority. The inspected path retains approval identity binding, daily policy enforcement, Emergency Stop checks, owner-scoped task/job APIs, reservations, and worker job fencing. Private chat still forces local inference and conversation/memory ownership filters are unchanged. No unrestricted context-sharing path was introduced. No delegation or parallel scheduling exists.

Existing test implementations exercise production orchestration and worker paths using disposable SQLite sessions with mocked side-effect dispatch. The fingerprint/provider unit tests separately isolate policy behavior. Desktop tests do not cover backend security internals; they were run as requested for regression.

## 6. Verification results

Commands were run from the indicated directories:

| Command | Result |
|---|---|
| `python -m pytest -q --basetemp=.p22431-review-final` (`backend`) | Exit 0; **131 passed** in 51.46s. One non-fatal `PytestCacheWarning`: environment denied writes to the repository `.pytest_cache` nodeids file. |
| `npm.cmd test -- --run --configLoader runner` (`apps/desktop`) | Exit 0; **18 passed, 3 files**. |
| `npm.cmd exec tsc -- --noEmit` (`apps/desktop`) | Exit 0. |
| `npm.cmd run build -- --configLoader runner` (`apps/desktop`) | Exit 0; production bundle built. |
| `git diff --check` | Exit 0; Git printed LF→CRLF working-copy warnings only. |
| Two separate Python processes constructing the same definition and calling `definition_fingerprint()` | Exit 0; identical 64-hex digest in both processes. |
| Disposable SQLite FK/index/delete probe | Exit 0; FK/index confirmed, invalid target rejected, parent delete blocked by append-only trigger, link preserved. |

The pytest cache warning did not affect tests. Git also reports inability to read the user-level `C:\Users\kumar\.config\git\ignore`; this is an environment warning, not a repository diff/test failure.

## 7. Worktree and scope integrity

At review start, there were 20 changed/untracked paths: remediation source and tests, the prior remediation report, and PROJECT_STATUS. No unrelated P2.2.4.2 or P2.2.3 worktree changes were present. No dependency manifests changed. The review itself only creates this report and updates PROJECT_STATUS. The Git index remains clean; no staging, commit, push, reset, or discard was performed.

## Finding summary and recommendation

| Severity | Finding | Required action |
|---|---|---|
| Critical | None. | — |
| High | None. | — |
| Medium | None confirmed in the three remediation areas. | — |
| Low | L-01: `ON DELETE SET NULL` cannot complete because the append-only trigger rejects the resulting ToolExecution update. | Align referential action with append-only retention before adding execution-row deletion/pruning. |
| Informational | Registry ledger/triggers are not tamper-proof against a local database administrator. | Retain local-first trust-boundary documentation. |

**Recommendation: CONDITIONAL APPROVAL.** Condition: preserve the current append-only retention contract and align/document the parent-delete behavior before any feature attempts to prune AgentExecution records. This condition **does not block delegation** under the existing single-process design as long as execution rows are retained; it blocks deletion/retention automation. No source fix was made during this review.

**Next approval required:** user review/approval of this independent verification. P2.2.4.4 remains unauthorized and was not started.
