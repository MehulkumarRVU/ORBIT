# ORBIT — Technical Architecture Specification

**Version:** 0.2.0  
**Target OS:** Windows 11 (16 GB RAM, Intel Core i5-10210U, Intel UHD Graphics)  
**Budget:** ₹0 / minimal

---

## 1. Architecture Philosophy

Modular monolith local-first architecture:
- **Desktop Client (`apps/desktop`)**: Tauri 2 + React 18/19 + TypeScript + Vite + Tailwind CSS + Lucide icons.
- **Backend Core (`backend`)**: Python + FastAPI + SQLAlchemy 2 + Pydantic v2 + SQLite (`orbit.db`).
- **Android Companion (`apps/android`)**: Expo React Native + TypeScript sharing contracts from `packages/shared-contracts`.
- **Local AI Runtime**: Ollama HTTP API (`http://127.0.0.1:11434`), auto-detecting installed models (currently `qwen2.5-coder:7b`).
- **Optional Cloud AI**: OpenAI-compatible & Gemini REST adapters driven strictly by environment variables (`ORBIT_CLOUD_PROVIDER`, `ORBIT_CLOUD_API_KEY`, `ORBIT_CLOUD_MODEL`).
- **Local Media Engine**: `ffmpeg` for real local MP4 video rendering in Video Studio.

## 2. Backend Module Layout

```text
backend/
├── app/
│   ├── main.py                  # FastAPI app, CORS, lifecycle, routers
│   ├── core/
│   │   ├── config.py            # Pydantic settings (.env support)
│   │   ├── database.py          # SQLAlchemy engine, SessionLocal, Base
│   │   └── logging.py           # Structured logging
│   ├── models/                  # SQLAlchemy ORM tables
│   ├── schemas/                 # Pydantic v2 request/response contracts
│   ├── intelligence/
│   │   ├── base.py              # AIProvider protocol & types
│   │   ├── local_provider.py    # Ollama provider (auto-detect models)
│   │   ├── cloud_provider.py    # Optional Gemini / OpenAI-compatible adapter
│   │   └── router.py            # Privacy-aware hybrid intelligence router
│   ├── memory/                  # Memory repository & service
│   ├── conversation/            # Conversation & chat service
│   ├── tools/
│   │   ├── registry.py          # Allowlisted tools & execution engine
│   │   └── application_launcher.py
│   ├── agents/
│   │   ├── planner.py           # Multi-step task planner
│   │   └── orchestrator.py      # Step runner with approval gates
│   ├── modules/                 # Domain hubs
│   │   ├── email_service.py     # Email drafting & approval outbox
│   │   ├── freelance_service.py # Client leads, proposals, income tracker
│   │   ├── social_service.py    # Social accounts, posts, calendar
│   │   ├── video_service.py     # Video projects, scripts, SRT, ffmpeg render
│   │   └── pairing_service.py   # Android companion pairing tokens
│   └── api/v1/                  # Versioned REST API routers
└── tests/                       # Pytest test suite
```

## 3. API Surface (`/api/v1`)

- `GET /health` — Service health, DB check, Ollama status, FFmpeg status
- `GET /system/stats` — CPU/RAM/disk/OS/hardware telemetry
- `POST /chat` — Send message, hybrid AI routing, persist conversation
- `GET /conversations`, `GET /conversations/{id}`, `DELETE /conversations/{id}`
- `GET /providers`, `GET /providers/health` — Available local & cloud providers/models
- `GET /memory`, `POST /memory`, `PATCH /memory/{id}`, `POST /memory/{id}/revoke`, `DELETE /memory/{id}`
- `GET /memory/shares`, `POST /memory/shares`, `POST /memory/shares/{grant_id}/revoke`
- `GET /tools`, `POST /tools/execute`, `GET /tools/history`
- `POST /agent/plan`, `GET /agent/tasks`, `GET /agent/tasks/{id}/memory-context`, `POST /agent/tasks/{id}/approve`, `POST /agent/tasks/{id}/execute`
- `POST /agent/tasks/{id}/recoveries/assess`, `GET /agent/tasks/{id}/recoveries`, `POST /agent/recoveries/{id}/decision`, `POST /agent/recoveries/{id}/admit`
- `GET/POST/PATCH/DELETE /email/drafts`, `POST /email/generate`, `POST /email/drafts/{id}/approve`
- `GET/POST/PATCH/DELETE /freelance/leads`, `POST /freelance/proposal`, `GET/POST /freelance/income`
- `GET/POST/PATCH/DELETE /social/accounts`, `GET/POST/PATCH/DELETE /social/posts`, `POST /social/generate`
- `GET/POST/PATCH/DELETE /video/projects`, `POST /video/projects/{id}/script`, `POST /video/projects/{id}/render`, `GET /video/projects/{id}/srt`
- `GET/POST/DELETE /pairing/devices` — Android pairing tokens & device registry

## 4. Security Architecture

- The documented development server binds to `127.0.0.1:8000`. With no `ORBIT_API_TOKEN`, owner routes accept loopback clients only; with a token configured, protected `/api/v1` routes require a constant-time token comparison. Health and pairing-token verification are narrow exceptions. Pairing tokens verify a paired device and do not grant owner API access.
- `SecurityAuthority` is the central gate for tools, agent steps, and sensitive module actions. Unknown action names fail closed as Red Zone; Red Zone actions cannot be approved. Yellow Zone actions require a server-side approval bound to the exact action, resource and canonical payload, with expiry and atomic single-use consumption, or an explicitly configured bounded daily policy.
- Emergency Stop state is persisted. It blocks authorization (including Green Zone work), cancels eligible agent tasks, background jobs and outstanding approvals, and requires explicit owner resume. It cannot guarantee interruption of an external side effect that already passed the final check or began dispatch.

## Agent execution and background jobs

`backend/app/agents/orchestrator.py::AgentOrchestrator.plan` persists a bounded plan in `AgentTask`; `AgentOrchestrator.execute` currently runs its steps inline in the authenticated HTTP request. `backend/app/tools/registry.py::ToolRegistry.execute` remains the allowlisted execution boundary, and each action is checked by `SecurityAuthority`. The desktop sends plan and execute requests through `apps/desktop/src/services/api.ts` and renders the stored task in `MemoryAndAgentsView.tsx`.

The synchronous execute route remains for compatibility, while the persistent SQLite job engine is available through `/api/v1/jobs`. Authenticated owner-scoped routes create, list, inspect and cancel jobs. Recovery uses repeated bounded batches, and running cancellation is cooperative at the orchestrator and tool-dispatch fences. There is no schedule API. SQLite WAL is configured in `backend/app/core/database.py`; worker transactions close before external handler dispatch.

P2.2.1 recommended a bounded SQLite worker. P2.2.2 implemented that foundation; P2.2.2.1 added owner/task/step approval binding, shared AgentTask reservations, monotonic job fencing generations, per-dispatch lease checks, serialized queue admission, and worker failure supervision. P2.2.2.3 fixed UTC persistence at the SQLite boundary and the task-fence lifetime after release. P2.2.3 adds iterative bounded recovery, cancellation persistence/API, cooperative cancellation propagation, a monotonic execution deadline, and recovery health metrics. P2.2.3.2 schedules periodic recovery sweeps after execution errors and couples background task reservations to current job ownership. P2.2.3 is approved for the documented single-process SQLite deployment; it does not support distributed workers or durable human approval waiting. Redis/Celery remains unused. See the [P2.2.3.3 independent verification](docs/audits/P2_2_3_3_INDEPENDENT_VERIFICATION.md), the [P2.2 audit](docs/audits/P2_2_BACKGROUND_JOBS_AUDIT.md), and earlier remediation reports.

### P2.2.4.1 Multi-agent architecture audit

P2.2.4.2 adds a code-controlled, versioned `AgentRegistry` with `orbit.generalist` v1, validated capability/category ceilings, provider/model preferences, disabled-state handling and deny-by-default context access. `AgentExecution` records owner, agent/version, task, execution ID, optional job ID and nullable parent execution ID. Authenticated APIs list enabled definitions and owner-scoped task executions. Effective agent capabilities are intersected with the parent capability set and enforced at `ToolRegistry`; this does not replace SecurityAuthority, Emergency Stop, approval, DailyPolicyLimit or the tool allowlist.

`AgentTask`, `Conversation` and `Memory` now carry explicit owner IDs. Startup adds columns and indexes, backfills preexisting rows to the established singleton `owner`, and maps legacy tasks to `orbit.generalist` v1 without changing IDs/content/status. Service/API reads and writes are owner-scoped. The mapping is not multi-user authentication or tenant isolation. Agent context access stays `none`; no memory/conversation is implicitly supplied. Planner routing remains `auto`, including the existing optional cloud fallback. P2.2.4.6 M1 added internal admission and parent/child persistence; P2.2.4.7 M2.1-M2.4 add the separately claimed and authorized sequential child lifecycle plus controlled root-parent resumption; ordinary orchestration, job enqueue and task reservation reject admitted child tasks, and child admission applies the canonical `ORBIT_JOB_MAX_PENDING` capacity under SQLite write serialization. Nested admission checks the persisted incoming delegation edge and parent yield checkpoint against owner, execution/task/job, root, depth, definition/privacy and generation identity. Nested admission and replay also verify complete ordered child-batch membership against the immutable request hash and child identity manifest, then validate task/execution/job linkage, permission/privacy ceilings, and a shared lifecycle contract. New immutable child manifests pin job ownership, execution ownership, and task-reservation generation at initial value zero. A legacy M1.5 identity-only manifest remains usable only for an unclaimed queued batch whose persisted generations still equal zero. A valid persisted batch has admitted edges with either coherent queued child state or running child records with the exact latest append-only checkpoint linked to the same owner, task, job, and execution and matching job/execution and reservation generations. Live phases are ready, attempt_started, dispatching, and step_completed; terminal, waiting-child, missing, stale, malformed, and inconsistent checkpoint states fail closed without repair. Legacy requests without a provable identity manifest are rejected. A historical pre-M1 schema fixture is derived from committed revision `eb6d089`; migration behavior and the remaining additive-FK limitation are documented in the [M1.3 assurance report](docs/audits/P2_2_4_6_M1_3_LINEAGE_MIGRATION_ASSURANCE.md). The shipped default agent has no child allowlist. Delegated children run only through the internal claim/authorization path and the sequential worker; ordinary job endpoints cannot enqueue admitted child tasks. Parent resumption is limited to the supported root-parent lifecycle. Public delegation endpoints, context grants, parallel inference, and recursive child execution remain unavailable. M2.5 acceptance evidence is in the [delegation hardening report](docs/audits/P2_2_4_7_M2_5_DELEGATION_HARDENING_ACCEPTANCE.md). See the [M1.11 running checkpoint provenance remediation report](docs/audits/P2_2_4_6_M1_11_CHECKPOINT_PROVENANCE_REMEDIATION.md), [M1.9 generation integrity remediation report](docs/audits/P2_2_4_6_M1_9_GENERATION_INTEGRITY_REMEDIATION.md), [M1.7 status remediation report](docs/audits/P2_2_4_6_M1_7_DELEGATION_STATUS_REMEDIATION.md), [M1.5 child-batch integrity remediation report](docs/audits/P2_2_4_6_M1_5_CHILD_BATCH_INTEGRITY_REMEDIATION.md), the [M1.1 blocker remediation report](docs/audits/P2_2_4_6_M1_1_BLOCKER_REMEDIATION.md), the [P2.2.4.6 M1 implementation report](docs/audits/P2_2_4_6_M1_CHILD_ADMISSION_IMPLEMENTATION.md), the [P2.2.4.2 implementation report](docs/audits/P2_2_4_2_AGENT_REGISTRY_IMPLEMENTATION.md), and the accepted P2.2.4 architecture reports.

### M3.1 task routing

`app.agents.routing` provides deterministic selection for general, coding, research, and desktop planning requests. The bounded task classifier uses explicit keyword matching; ambiguous objectives resolve to the generalist. Candidate eligibility requires the latest enabled registered definition, a consistent immutable ID/version fingerprint, `task.plan`, all task-required capabilities, and an effective permission/privacy intersection. Only the verified `orbit.generalist` is a fallback, and it is checked against the same requirements. Explicitly requested agents never silently fall back. Routing persists its resolved task type, decision explanation, rejected candidate reasons, agent version/fingerprint, and privacy ceiling on `AgentTask`. New specialization metadata is fingerprinted; empty metadata is omitted to preserve historical fingerprints. The task metadata migration is additive and defaults preexisting tasks to `legacy`. Provider availability is not health-probed: provider routing still enforces the stored privacy ceiling at inference dispatch. ToolRegistry and SecurityAuthority continue to enforce actual tool permissions and approval. This milestone adds no delegation admission path, public delegation endpoint, context grant, parallel inference, or recursive execution.

### M3.2 decomposed proposals

`app.agents.decomposition` uses bounded deterministic complexity signals and the existing privacy-constrained provider router. Plans contain 2-3 strict task records, ordered by dependencies and stable input order, and route through M3.1 under the root's effective permissions and privacy. Task IDs are stable UUID5 values scoped by owner and root. Canonical plan JSON and a SHA-256 fingerprint are stored with the owner-scoped root task and definition pins in one transaction. M3.2 creates proposals only.

### M3.3 controlled plan approval and admission

`AgentPlanApproval` stores one owner/root-scoped decision bound to the exact plan fingerprint; the plan fingerprint covers root and child identities, registry versions/fingerprints, effective permissions, privacy ceilings, dependencies, and execution order. `POST /api/v1/agent/tasks/{task_id}/decomposition/decision` requires owner authentication and an exact fingerprint for approve, reject, or revoke. A short-lived approval starts proposed and has a one-hour admission window. `AgentPlanEvent` is append-only through SQLite triggers and stores safe lifecycle metadata without plan text or credentials; the owner-scoped `GET /api/v1/agent/tasks/{task_id}/decomposition/events` returns sanitized history.

Approval alone does not create child records or jobs. The desktop displays the proposal for explicit approval/rejection and requires a separate explicit admission action; the owner may also separately submit the existing `POST /api/v1/jobs` request for the root task. JobService rejects proposed, rejected, expired, revoked, stale, or mismatched plans. The fenced worker revalidates the approval, current registry definitions/fingerprints, routed capabilities, and privacy snapshot inside the existing `BEGIN IMMEDIATE` M1 admission transaction. That transaction binds the approval to the admission request, charges the existing delegation budget, creates the complete child batch and jobs, and yields the parent atomically. Failed admission rolls back the approval binding and child batch. Repeated root-job requests use the existing idempotency key; admission replay uses the M1 persisted batch validator. Emergency Stop and SecurityAuthority remain authoritative; Emergency Stop revokes and audits all unadmitted plan approvals, while already-admitted work follows the existing global cancellation path. Revocation cancels queued root jobs and requests cancellation for running pre-admission jobs. No work is automatically admitted by approval itself; child work remains sequential under existing M2 controls, and context sharing, parallel inference, and unrestricted recursive delegation remain unavailable.

### M3.4 controlled multi-agent execution orchestration

After explicit admission creates the atomic child batch, the existing sequential `JobWorker` advances only the earliest dependency-ready plan child through the M2 delegated claim, authorization, lease, checkpoint, and execution fences. Each child boundary revalidates the admitted plan snapshot, owner, agent definition fingerprints, effective permission/privacy ceilings, dependencies, Emergency Stop, and SecurityAuthority. An earlier child must have a verified successful terminal result before a dependent child can be claimed. A failed, cancelled, stale, or inconsistent plan stops queued descendants; uncertain side effects are not replayed.

Plan progress is derived from existing durable task, job, execution, checkpoint, parent-resume, and append-only plan-event records. Parent resumption remains the M2 verified-result-manifest path and occurs only after every required child has a coherent successful terminal checkpoint. Reconciliation is idempotent; no new execution engine, table, migration, public delegation endpoint, or dependency was added. The authenticated owner-scoped `GET /api/v1/agent/tasks/{task_id}/decomposition/status` returns safe progress and failure classifications. The desktop displays approval/orchestration state and subtask progress but does not approve or start execution automatically. Sequential execution, SecurityAuthority, Emergency Stop, and existing owner/job/claim fences remain mandatory; parallel inference and unrestricted recursive delegation remain unavailable. Verification evidence and scope limitations are recorded in the [M3.4 orchestration report](docs/audits/P2_2_4_7_M3_4_CONTROLLED_ORCHESTRATION.md).

### M3.5 end-to-end reliability acceptance

M3.5 adds an API-to-worker acceptance regression for proposal, explicit approval, separate idempotent root-job admission, sequential child completion, verified parent resumption, and owner-scoped persisted status. Existing M2/M3 tests cover cancellation, expiry, failure propagation, stale generations, registry and permission/privacy drift, Emergency Stop, uncertain side effects, duplicate reconciliation, and atomic rollback. No runtime architecture or schema change is introduced by this acceptance milestone. Results and scope limitations are recorded in the [M3.5 acceptance report](docs/audits/P2_2_4_7_M3_5_END_TO_END_ACCEPTANCE.md).

### M4.1 context-aware agent memory

The existing SQLite `Memory` table now carries additive scope, agent, task-provenance, revocation, and expiry metadata. User, project, task-history, and agent-specific memories are retrieved locally with bounded lexical relevance, specialization, importance, and recency ranking. Each agent definition's separate `memory_access` policy is included in its immutable fingerprint; v2 definitions opt into owner-memory retrieval while historical v1 definitions retain their original fingerprints and deny-by-default behavior. Delegated child retrieval requires both the child and parent definitions to opt in and never copies a parent's agent-private context.

Planning injects at most five memory excerpts with a 5,000-character total bound as untrusted contextual data. Current instructions and SecurityAuthority/approval policy take precedence. Only owner-authorized, unexpired, unrevoked, credential-free memories are considered; private entries require an effective `local_only` privacy ceiling, and the task's privacy ceiling remains authoritative at provider dispatch. A metadata-only manifest records IDs, provenance, relevance explanations, and content hashes on `AgentTask`; it is revalidated before execution, and the display endpoint returns content previews only while that same memory remains authorized. Memory does not authorize tools, cross owner/agent boundaries, trigger automatic persistence, or bypass Emergency Stop. The desktop exposes memory scope/provenance, explicit revocation, and the current authorized context supplied during planning. Ranking is lexical, not vector/semantic search, and persisted task manifests preserve metadata rather than a copy of memory content.

### M4.2 explicit cross-agent memory sharing

The additive `agent_memory_share_grants` SQLite table stores the owner, source and recipient agent IDs, a single memory reference and content digest, the private/public state at grant time, the `planning_context`-only scope, both pinned registry versions and fingerprints, expiry, and revocation time. Owner-authenticated create/list/revoke routes require a live memory and current enabled definitions with `owner_memory` access. Sharing any agent-scoped memory is explicit; there is no implicit cross-agent or cross-owner retrieval. Memory revocation and approved deletion also revoke extant grants while retaining metadata-only history.

Retrieval validates the owner, recipient, source identity, grant status, memory digest/privacy snapshot, both current registry fingerprints, credential filter, and the task's effective privacy ceiling. Private shared context is available only under `local_only`; grants do not widen task permissions, tool access, or provider choice. The same grant is checked again immediately before provider dispatch and whenever persisted context is revalidated for display or execution. Shared prompt data contains source provenance and is explicitly marked as untrusted; audit events record identifiers and non-content policy metadata only, never memory contents or their content hashes. The desktop lists grant status and expiry and requires an explicit confirmation to create or revoke a planning-context grant. Cross-agent grants do not authorize execution and are not recursive delegation.

### M4.3 controlled adaptive replanning

`POST /api/v1/agent/tasks/{task_id}/decomposition/replan` is an explicit proposal action for a terminal failed or cancelled admitted plan. It verifies the owner, immutable plan and admission bindings, current root/child registry and permission snapshots, terminal child states, result payloads and terminal checkpoints. Replanning context includes only provenance-verified successful child results and currently authorized memory; both are marked untrusted, credentials are rejected, and Emergency Stop/SecurityAuthority plus memory-grant checks gate provider dispatch.

Each revision is a separate `AgentTask` and approval, linked to its parent task and plan fingerprint by the additive `agent_plan_revisions` table. Revision number, source objective, verified-result manifest, generated task plan, and original execution deadline are fingerprint-bound. The proposed diff lists added, removed, modified, and retained work. Revisions allow at most three tasks (including a single remaining task) and three attempts per lineage. Uncertain child outcomes and expired deadlines fail closed. Existing plan approval and separate job admission remain mandatory; no revision creates child tasks or jobs automatically. At admission and child/parent execution boundaries, the existing M2/M3 authorization and sequential worker checks remain authoritative.

The desktop exposes a user-entered reason and a distinct “Propose revision” action only for eligible failed/cancelled plans. The new proposal is displayed for review and must be approved and admitted through the existing controls. The diff is deterministic by exact/approximate task-description matching; it is a review aid rather than a semantic proof that inference never suggested out-of-scope work. Provider calls that lose process state leave an auditable in-progress reservation and fail closed rather than automatically retrying inference.

### M4.4 intelligent failure recovery

The additive `agent_failure_recoveries` table stores an owner-scoped assessment bound to a failure fingerprint, source job/execution, source plan, agent definition and registry version, and privacy ceiling. Classification uses persisted failure metadata and the latest verified execution checkpoint; evidence excludes raw error summaries and credential-like content. M3.1 is reused only to enumerate replacement candidates within the original capability and privacy ceilings. Recovery does not read memory, dispatch a provider during assessment, create a retry job, or automatically replay an uncertain side effect.

The owner-authenticated recovery routes record and list assessments, accept explicit approve/reject decisions, and admit approved material recovery only by calling M4.3. Admission creates a revised plan proposal and no child task or job; the separate M3.3 plan approval/admission path is still required. Assessment, decisions, and admission revalidate the failure fingerprint, registry/plan binding, privacy and permissions, expiry, retry/replan limits, Emergency Stop, and SecurityAuthority. SQLite `BEGIN IMMEDIATE` serializes assessment and decision writes; duplicate assessments and requests are idempotent. `agent_failure_recovery_events` stores metadata-only history and is guarded by append-only update/delete triggers. The lineage is capped at three recovery/revision attempts. The desktop keeps analysis, recovery approval, recovery admission, revised-plan approval, and execution as distinct user actions.

This remains a bounded proposal system, not an automatic recovery executor or production-readiness guarantee. M2 retains ownership of safe retries, claim/lease/generation fences, checkpoints and execution. An operation already dispatched to an OS/provider cannot be recalled; uncertain outcomes require human intervention. Existing single-owner, single-process SQLite and sequential-execution limitations remain.

### M4.5 advanced intelligence acceptance

M4.5 is an acceptance and integration-validation milestone, not a new runtime subsystem. It requires the complete M2-M4 lifecycle to remain state-consistent across memory, share grants, plans, approvals, revisions, jobs, executions, checkpoints, recovery assessments/events, and parent-resume records. Complex plans continue through M3.1-M3.5 and M2 worker fences; memory and grants remain planning-only context under owner/privacy/registry revalidation; replanning and recovery remain explicit proposal workflows. Duplicate/concurrent requests must be idempotent; stale registry, permission/privacy, plan/failure/result identities, Emergency Stop, and owner mismatch must fail closed.

The desktop exposes the approved-plan, orchestration, memory/context, sharing, replan, and recovery states without adding automatic approval or execution triggers. The acceptance scope is one local owner and one sequential SQLite process. It does not certify distributed workers, parallel inference, exactly-once external side effects, live providers, packaged native rendering, or multi-tenant deployment. Evidence is in the [M4.5 acceptance report](docs/audits/P2_2_4_7_M4_5_ADVANCED_INTELLIGENCE_ACCEPTANCE.md).

### P2.2.2 SQLite job engine

`POST /api/v1/jobs` accepts only an `agent_task_execution` request (`task_id`, optional exact approval IDs) and requires an `Idempotency-Key`; `GET /api/v1/jobs` and `GET /api/v1/jobs/{id}` return only records scoped to the current owner identity. Current auth supports one owner, so the persisted owner key is the non-secret stable value `owner`; token material is never stored. The existing synchronous agent execute endpoint remains available for compatibility.

`BackgroundJob` stores validated minimal input, lifecycle timestamps/state, attempts, retry timing, lease expiry, worker token and monotonically increasing ownership generation. `BackgroundJobEvent` stores redacted lifecycle events and is append-only by SQLite triggers. `init_db` additively creates job tables and adds AgentTask reservation and ApprovalRequest task-binding columns. Jobs transition through `queued → running → succeeded|failed|cancelled`, or `running → retry_wait → running|failed|cancelled`. Application validation and a SQLite trigger reject invalid transitions; terminal states cannot be reopened.

FastAPI lifespan starts one sequential `JobWorker` after database initialization. A conditional update claims a due row and commits before handler work. Once an AgentTask reservation is acquired, every heartbeat renews the BackgroundJob lease and matching AgentTask reservation in one SQLite `BEGIN IMMEDIATE` transaction. It verifies owner, job token/generation/live expiry, task reservation token/generation/live expiry and task state; either both expiry values advance to the same deadline or both updates roll back. SQLite busy/errors fail closed and stop dispatch until ownership can be re-established. Periodic bounded recovery sweeps continue after startup and execution/finalization errors. Queue polling, lease duration, recovery batch size, execution timeout, pending capacity, attempt limit, retry base/max and shutdown drain warning timeout remain configurable with `ORBIT_JOB_*` settings.

`AgentExecution.id` is the stable logical identity for a background AgentTask and is reused across worker attempts and lease generations. `BackgroundJob.ownership_generation` fences claims; it is not a new execution identity. `AgentExecutionCheckpoint` stores append-only monotonically versioned metadata bound to owner, job, task, execution, job generation and task-reservation generation. It stores a step cursor, phase and SHA-256 digest of the task's already-persisted step JSON; it does not copy prompts, credentials, screenshots or tool payloads. SQLite triggers reject checkpoint updates and deletes. Each step commits a `dispatching` checkpoint before a tool call and a `step_completed` checkpoint with sanitized task results after it. A stale worker cannot advance the execution version or append a checkpoint.

On expired AgentTask jobs, recovery validates execution identity, registry fingerprint, latest checkpoint version, task-state digest and both lease expiries. A safe `ready`, `attempt_started` or `step_completed` checkpoint can schedule the same logical execution for resume at its persisted cursor. A `dispatching` checkpoint without a committed result is treated as an uncertain side effect and fails closed without replay. A task already durably completed can reconcile its job to succeeded. Legacy/malformed execution state without a verifiable checkpoint is not resumed. Generic job retry policy remains unchanged. This is at-least-once infrastructure around external systems, not exactly-once external execution.

The worker calls `AgentOrchestrator.execute`, which checks Emergency Stop and routes tool steps through `ToolRegistry`/`SecurityAuthority` and daily policy checks. Agent-step approvals remain bound to owner, task and step alongside exact operation/resource/payload; generic approvals remain operation-bound. Job claims, task reservations, checkpoint writes and finalization are fenced by current owner/token/generation/expiry. An expired reservation is cleared only with a matching CAS. Recovery resumes only from a verified checkpoint whose step has not begun; otherwise the execution is failed for review. `POST /api/v1/jobs/{id}/cancel` terminalizes queued/retry-wait jobs or records cancellation for running jobs. Cancellation and Emergency Stop block later dispatches, but an already-started OS/provider operation may finish. Human approval waiting is still not a durable job state. Shutdown and execution timeout remain cooperative and do not forcibly stop arbitrary synchronous handlers. AgentTask work is not automatically retried after an uncertain side effect. No child-agent delegation, scheduler, Redis/Celery, or parallel inference was implemented in this milestone. See the [P2.2.4.5 durable execution foundation report](docs/audits/P2_2_4_5_DURABLE_EXECUTION_FOUNDATION.md) and [P2.2.3.2 remediation review](docs/audits/P2_2_3_2_RECOVERY_LEASE_REMEDIATION.md).
- Windows application launching uses an explicit allowlist and `shell=False`; file tools resolve paths under configured allowed roots. No arbitrary model-generated shell execution is available.
- Secrets are configured through environment variables (`.env` is gitignored). Tool and policy audit inputs/outputs redact recognized credential fields and patterns before storage. SQLite triggers prevent application-level update/delete of audit rows; they do not protect against a local OS principal with direct database-file control.
- The current authentication model is one owner on a local machine, not multi-user identity or tenant isolation. See `docs/audits/P0_SECURITY_REVIEW.md` for evidence, tests and residual risks.

## 5. Voice Runtime

- Desktop speech recognition is user-started through the Web Speech API. The browser/WebView chooses its recognition service, so audio may be processed outside ORBIT; ORBIT receives only recognized transcript text. Chat routing remains governed by the existing privacy selector and local-first Ollama router (Private mode requests local inference).
- Speech output uses the host Web Speech synthesis implementation. Starting microphone input interrupts current speech output; recognition errors are surfaced in the UI, and stale recognition/synthesis events are ignored after cancellation.
- Chat HTTP requests support cancellation from the desktop. Aborting a client request does not guarantee that backend/provider work already underway stops immediately.
- No wake-word detector or local speech model is enabled. Local wake/ASR requires an approved native runtime route because the candidate Windows binaries have not passed the documented Code Integrity review. Push-to-talk remains the only microphone activation path.

## 6. Language Handling

| Capability | State | Behavior |
|---|---|---|
| English text | Supported | Explicit response instruction; auto mode defaults Latin-script text to English but does not distinguish English from other Latin-script languages. |
| Hindi text | Supported | Explicit Hindi choice or heuristic detection when Hindi markers appear in Devanagari. Prompt requests Devanagari output. |
| Hinglish text | Partially supported | Explicit choice or heuristic Latin-script marker detection. Detection is intentionally lightweight and may misclassify short/code-switched text. |
| Other Indian languages | Planned, not supported | Bengali/Assamese, Punjabi, Gujarati, Odia, Tamil, Telugu, Kannada, Malayalam and additional languages need separate detection, prompt, and quality evaluation. Unsupported-script auto input retains the conversation language, or defaults to English for a new conversation. |
| Speech recognition language quality | Unverified | Browser-managed Web Speech service behavior is outside ORBIT's control. No English/Hindi/Hinglish speech engine acceptance test has been run. |

`ChatRequest.language` accepts `auto`, `en`, `hi`, or `hinglish`; omitted values retain the API's legacy English default. In auto mode, supported text is detected per message. Ambiguous/unsupported input uses the prior conversation language. The effective response language is returned by the API, stored on the conversation, passed into the system prompt, and used to select a matching installed TTS voice when available. Text inputs and memory content/tags are normalized to Unicode NFC on write and query. P1.3 adds backward-compatible SQLite columns for conversation privacy and memory category keys/provenance/update times; see the memory architecture below.

Prompt routing is verified with hermetic tests, but actual Ollama/cloud model adherence and per-language response quality remain unverified. Language capability claims refer to text prompt handling, not speech recognition.

## 7. Persistent Memory Architecture

- **Storage:** Memory remains in the existing SQLite `memories` table. P1.3 adds nullable `memory_key`, nullable source conversation/message IDs, and `updated_at`; existing records receive `updated_at = created_at`. Conversation rows gain a persistent `is_private` flag. Startup performs additive SQLite migrations; legacy conversations default to non-private because older records have no reliable privacy marker.
- **Categories and normalization:** Pydantic constrains categories to `fact`, `preference`, `project`, `contact`, `goal`, `rule`, or `note`. Content and tags are normalized to Unicode NFC. Stable keys are derived for a small set of common corrections (name, location, timezone, response style, language); other exact normalized duplicates are detected within category and privacy scope. A correction updates the keyed record and its timestamp/provenance.
- **Extraction:** The user must issue an explicit remember/save-to-memory instruction. Extraction examines only the user's current message, only when memory is enabled, and only in a non-private conversation. Extracted content is private by default. Credential-like content is rejected from persistent memory. No implicit summarization or assistant-generated memory is stored.
- **Retrieval:** Retrieval filters expired entries and excludes private entries unless explicitly requested by the conversation service for local inference. Candidate records are scored with Unicode token overlap, document frequency, exact phrase bonus, and a small importance tie-breaker; zero-overlap records are never included. Memory text is framed as untrusted contextual data in the system prompt and cannot grant policy or approval authority.
- **Privacy and routing:** Once a conversation becomes private, its privacy flag remains latched. The service forces local routing for that conversation, skips extraction, and can retrieve private memories only into that local request. A non-private cloud/auto request cannot receive private memories. Conversation and memory APIs remain behind the owner authentication middleware; this is still a single-owner local database, not tenant isolation.
- **Search trade-off:** SQLite FTS5 is available in the tested Python SQLite build, but FTS5 remains lexical and would add tokenizer/index synchronization complexity without solving semantic paraphrases. Current bounded memory sets use dependency-free lexical ranking. No vector extension, embedding model, PostgreSQL, or external service is introduced. Semantic retrieval remains a future evaluation if measured recall justifies its storage and runtime cost.
- **Limits:** Retrieval cannot infer equivalence when wording shares no tokens. Heuristic extraction and category/key assignment may miss or misclassify phrasing. Legacy conversation privacy cannot be reconstructed retrospectively. Manual memories remain subject to the existing owner-authorized CRUD path; private entries are excluded from cloud context, while explicitly non-private entries may be included when relevant.

Detailed implementation evidence and verification are in `docs/audits/P1_3_MEMORY_REVIEW.md`.

## 8. Reliability and Test Boundaries

- Backend tests are organized as hermetic unit tests for memory, language, security, and AI routing, plus FastAPI integration tests using temporary file-backed SQLite databases and stubbed providers. Security regressions include owner-auth checks, atomic approval/policy behavior, Emergency Stop persistence, and append-only audit checks.
- Desktop Vitest tests cover API request construction, token header behavior, transport/HTTP errors, cancellation, recovery on a later successful call, and voice locale/result/error helpers. `tsc --noEmit` and `npm run build` are separate required checks.
- Startup is tested through the FastAPI lifespan context with database initialization stubbed; SQLite state and migration behavior are exercised using real temporary databases and engine restarts.
- No coverage instrumentation dependency is added. Test counts are recorded per run; line/branch coverage percentages are not measured.
- Provider tests are hermetic and inject failures/successes. Ollama availability is probed separately by `/health` and `/providers/health`; configured cloud health currently indicates configuration, not a live credential/network validation.
- Browser/WebView end-to-end, native Tauri lifecycle, physical microphone, speech-recognition quality, actual voice cancellation timing, live cloud requests, and multi-hour resource/performance measurements require the host runtime, approved Code Integrity path, hardware, or external services. They are not inferred from unit tests.
- Aborting a desktop chat request stops the client-side wait; it does not guarantee cancellation of provider computation already started by the backend. API/provider operations have request timeouts where applicable but no global inference concurrency limit or retry circuit breaker.

See `docs/audits/P1_4_RELIABILITY_REVIEW.md` for the current results and residual risks.

## 9. Screen Capture Foundation

P2.1.1 implements an opt-in, one-shot capture only. The desktop calls `navigator.mediaDevices.getDisplayMedia()` directly from the Capture Screen click path, draws one frame to a temporary canvas, scales it to at most 1920×1080, encodes a JPEG, and stops every capture track. The current Tauri capability remains `core:default`; no native plugin or dependency was added. Unsupported APIs, permission denial, and picker cancellation are reported in the UI. The packaged WebView2 picker has not been manually verified.

The desktop sends raw `image/jpeg` to authenticated `POST /api/v1/screen/capture`. The endpoint enforces a 2 MiB body cap, baseline JPEG marker/scan framing, and 1920×1080 maximum dimensions. It checks Emergency Stop and authorizes `screen_capture` through `SecurityAuthority` with daily policy disabled. The response acknowledges validation and discard. Only byte count, MIME type, and dimensions are placed in the existing audit record; image bytes are never included. The handler uses a bounded in-memory buffer and clears it on completion or error. No image goes to Ollama, a cloud provider, conversation history, or memory. There is no AI analysis, OCR, vision model, agent/tool call, preview persistence, or screenshot database schema.

The JPEG check validates framing and dimensions without decoding the compressed pixel stream. It is sufficient for this discard-only foundation, but it does not establish that all structurally framed JPEG scan data can be decoded. This must be revisited before any downstream image processing. Python/browser memory is released best-effort, not securely zeroized. Cancellation aborts client transfer and stops tracks once the picker returns; WebView `getDisplayMedia()` does not expose an app-controlled way to close a picker that is already open.

A future visual reasoning phase needs a separate local-only provider design and security review; it must not turn this capture endpoint into inference or automatic cloud fallback. A screenshot never grants desktop automation authority. Prior audit model inventory and inference proposals are planning context only. No vision model is installed, and no image inference or quality claim is made. See [P2.1.1 capture review](docs/audits/P2_1_1_CAPTURE_IMPLEMENTATION.md) and the historical [P2.1 architecture proposal](docs/audits/P2_1_SCREEN_INTELLIGENCE_ARCHITECTURE.md).
