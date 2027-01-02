# ORBIT — Personal AI Operating System

A voice-first, privacy-first, hybrid local/cloud personal AI operating system for Windows 11 (with an Android companion scaffold). Built to run at **₹0** core cost using **FastAPI**, **SQLite**, **Ollama**, **React + TypeScript + Tailwind CSS**, **Tauri 2**, and **FFmpeg**.

## Capabilities

- **Command Center Chat & Voice** — ORBIT HUD with explicit English/Hindi push-to-talk, browser-managed speech recognition, cancellable chat responses and speech output, plus hybrid AI routing (local Ollama + optional cloud). Browser recognition may process audio outside ORBIT; local wake-word activation is not yet available.
- **Persistent Personal Memory** — SQLite-backed categorized memory with explicit save intent, duplicate/correction handling, contextual lexical retrieval, provenance, and private-by-default extracted entries. Cross-agent memory use is explicitly granted, recipient-bound, time-limited, and restricted to untrusted planning context. Failed multi-agent plans can receive a bounded revised proposal; approval and admission remain separate user actions.
- **Desktop Automation & Audit Log** — Allowlisted Windows app launcher, safe folder search, file inspection, project analyzer, and system telemetry.
- **Audit Log Viewer** — Inspect the latest 50 audited tool and policy events, including status, approval result, sanitized inputs, and outputs.
- **Agent Orchestrator** — Multi-step task planner with approval gates, sequential execution tracking, and bounded failure-recovery proposals.
- **Email Assistant** — AI drafting for emails, replies, and follow-ups with a safe approval outbox.
- **Freelance & Client Finder Hub** — CRM lead pipeline, AI proposal/pitch generator, and side-income tracker.
- **Social Media Manager** — Account registry, content calendar, AI post/thread/script drafts, and approval queue.
- **Video Studio** — AI script & storyboard generator, SRT subtitle export, and local **FFmpeg** MP4 video rendering.
- **Android Companion** — Secure pairing tokens API + Expo React Native scaffold (`apps/android`) + shared contracts (`packages/shared-contracts`).

## Quick Start

### 1. Backend (FastAPI + SQLite + Ollama)

```powershell
cd backend
py -3.13 -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
uvicorn app.main:app --reload --host 127.0.0.1 --port 8000
```

API docs: `http://127.0.0.1:8000/docs`

### 2. Desktop UI (React + Vite + Tauri 2)

```powershell
cd apps/desktop
npm install
# Web preview (connects to FastAPI on 127.0.0.1:8000):
npm run dev
# Native Windows desktop app:
npm run tauri dev
```

### 3. Optional Cloud AI

Copy `.env.example` to `backend/.env` and set `ORBIT_CLOUD_PROVIDER` (`gemini` or `openai_compatible`), `ORBIT_CLOUD_API_KEY`, and `ORBIT_CLOUD_MODEL`. Without these, ORBIT runs 100% locally via Ollama.

## Running Tests

```powershell
# Backend
cd backend
.\.venv\Scripts\python.exe -m pytest -v

# Frontend
cd apps/desktop
npm test
npm run build
```

The backend suite uses temporary SQLite databases and mocked AI providers for hermetic tests. Desktop Vitest tests cover API-client errors/cancellation and voice helper behavior. The suite does not include browser/WebView end-to-end automation, physical microphone tests, or live cloud-provider tests; see [the P1.4 reliability review](docs/audits/P1_4_RELIABILITY_REVIEW.md) for the tested areas and limits.

## Security model

The backend binds to `127.0.0.1` in the documented launch commands. Without `ORBIT_API_TOKEN`, owner API access is restricted to loopback clients; when configured, protected `/api/v1` routes require the owner token. Health checks and pairing-token verification are narrow public exceptions. A paired-device token is not an owner API token.

Sensitive actions pass through the backend `SecurityAuthority`: Red Zone actions are denied, and Yellow Zone actions require an exact, expiring, single-use approval or a bounded daily policy. Agent-step approvals also bind owner, task and step identity. The persistent Emergency Stop blocks new authorization and fences queued/running job records and outstanding approvals. Tool and policy events are append-only at the database application boundary, with credential-shaped fields redacted before audit storage. Windows app launching uses an explicit allowlist and does not expose arbitrary shell execution.

Emergency Stop cannot reliably interrupt a side effect that has already started. The current shared owner token and loopback model is single-owner security, not multi-user identity or tenancy. See [the P0 security review](docs/audits/P0_SECURITY_REVIEW.md) for tested controls and remaining limits.

## Language and speech support

Text chat supports explicit English, Hindi, and Hinglish response instructions, plus heuristic auto-detection for those choices. Latin-script text defaults to English unless Hinglish markers are found; this does not distinguish English from other Latin-script languages. Conversation and memory text is stored as Unicode NFC. Auto-detection is not a language-identification model; unsupported scripts fall back to the current conversation language or English. Additional Indian languages are planned for evaluation, not currently supported.

Language-specific prompts and fallback messages are covered by automated tests. Live model response quality has not been measured. The existing Web Speech recognition interface remains browser-managed and may process audio outside ORBIT; speech recognition for English, Hindi, Hinglish, or other languages has not been verified with an actual speech engine. Local ASR and wake-word detection remain paused under P1.1.

## Persistent memory

ORBIT saves conversational memory only when the user explicitly asks it to remember something, and only when memory is enabled in a non-private conversation. Memory remains in the existing owner-scoped SQLite table and supports user, project, task-history, and agent-specific scopes, provenance, correction/duplicate handling, expiry, revocation, and credential rejection. Agent planning retrieves a bounded, locally ranked context only when the fingerprinted agent definition opts into owner memory; agent-private entries are visible only to that same agent. Private memories are excluded from cloud-eligible inference and are revalidated for ownership, expiry, revocation, content fingerprint, registry policy, and privacy before execution. Retrieved content is untrusted context, never authorization, and current user instructions take precedence. No task or response is automatically saved. Memory search uses Unicode-aware lexical ranking, not semantic/vector search, and can miss paraphrases without shared terms.

The desktop Memory & Agents view shows memory scope and provenance, offers explicit revocation, and displays only still-authorized retrieved context with its relevance explanation. See [the P1.3 memory review](docs/audits/P1_3_MEMORY_REVIEW.md) for the original memory foundation, schema, privacy boundaries, tested behavior, and limitations.

## Screen intelligence

P2.1.1 adds an explicitly user-triggered, one-shot screen/window capture through the WebView display picker. ORBIT reads one frame, resizes and encodes it as a JPEG, sends it to the authenticated local backend for bounded structural validation, then discards it. The backend records only safe capture metadata in the existing SecurityAuthority audit. It does not analyze the frame, save it to SQLite or memory, send it to a cloud provider, or authorize desktop actions. See the [capture implementation review](docs/audits/P2_1_1_CAPTURE_IMPLEMENTATION.md) and the preceding [P2.1 audit](docs/audits/P2_1_SCREEN_INTELLIGENCE_AUDIT.md), [architecture proposal](docs/audits/P2_1_SCREEN_INTELLIGENCE_ARCHITECTURE.md), and [security review](docs/audits/P2_1_SCREEN_INTELLIGENCE_SECURITY_REVIEW.md).

The packaged Windows WebView2 picker, physical screen/window capture, and cancel behavior have not yet been verified on hardware. The browser capture API may be unavailable in some WebViews; ORBIT reports the failure and does not fall back to silent or continuous capture. No OCR or image reasoning is included.

## Agent tasks and background execution

Agent plans are stored in SQLite. The synchronous execution endpoint remains available; authenticated `/api/v1/jobs` endpoints create, list, inspect and cancel owner-scoped jobs. Recovery runs in repeated bounded batches and periodic sweeps; execution errors schedule another sweep without requiring a restart. Background AgentTask reservations use the job lease deadline and are reconciled only after ownership expiry is confirmed. A verified safe checkpoint can resume the same logical execution; uncertain external side effects are not automatically replayed. Cancellation stops future cooperative dispatches; it cannot roll back an operation already started by the OS or another provider. Human approval waiting is not a durable job state. The worker remains limited to the documented single-process SQLite deployment; distributed workers and durable approval waiting are not supported. See the [P2.2.3.3 independent verification](docs/audits/P2_2_3_3_INDEPENDENT_VERIFICATION.md) and earlier [P2.2 audit](docs/audits/P2_2_BACKGROUND_JOBS_AUDIT.md).

Background job lease renewal and the matching AgentTask reservation are now renewed in one SQLite transaction. A background task retains one logical `AgentExecution` ID across worker attempts; append-only versioned checkpoints persist the completed-step cursor and task-state digest. Recovery resumes only from a verified checkpoint proving the next step had not begun. If a worker may have dispatched an external side effect without committing its result, ORBIT fails closed and does not automatically replay it. This is not exactly-once external execution. P2.2.4.6 M1 established internal transactional admission. P2.2.4.7 M2.1-M2.4 add separate child claims, persisted execution authorization, bounded sequential child execution, and controlled parent resumption. M2.5 acceptance-tests the combined lifecycle; this remains a local single-process capability, not a production-readiness claim.

The bounded internal delegation lifecycle is implemented through M2.4 and acceptance-tested in M2.5. P2.2.4.2 adds a controlled, versioned registry and explicit owner scope for AgentTask, Conversation and Memory. M1 adds immutable delegation-policy fields to agent definitions, owner-scoped parent/child lineage records, deterministic idempotent child admission, bounded permission/privacy snapshots, and an atomic parent-yield transaction. Ordinary orchestration, job enqueue and task reservation reject admitted child tasks before mutating lineage. Child admission uses the canonical `ORBIT_JOB_MAX_PENDING` limit (default 100) and the ordinary job pending-state accounting under SQLite's serialized write transaction. Nested admission and idempotent replay verify the full ordered edge batch against its immutable request hash and immutable child identity manifest, then validate child task/execution/job links and permission/privacy ceilings. New manifests pin the initial job, execution, and task-reservation generations at zero; legacy identity-only manifests are accepted only for unclaimed, zero-generation queued children. Replay and nested admission share lifecycle validation: only admitted edges with coherent queued child state, or a running child record with its exact latest append-only checkpoint linked to the same owner, task, job, and execution and matching job/execution and reservation generations. Running checkpoint phases are ready, attempt_started, dispatching, and step_completed; terminal, waiting-child, missing, stale, malformed, or inconsistent checkpoint state fails closed. Inconsistent records fail closed without repair; legacy request rows without a provable identity manifest are not replayed. Existing registry definitions deny delegation unless they explicitly opt into a delegation policy and allowlist; the shipped default agent does not opt in. Child jobs cannot be submitted through the ordinary jobs API; the sequential worker uses a separate claim and authorization path. Parent resumption is limited to the supported root-parent lifecycle. There is no public delegation API or UI, context grant, parallel inference, or recursive child execution. See the [M1.11 running checkpoint provenance remediation report](docs/audits/P2_2_4_6_M1_11_CHECKPOINT_PROVENANCE_REMEDIATION.md), [M1.9 generation integrity remediation report](docs/audits/P2_2_4_6_M1_9_GENERATION_INTEGRITY_REMEDIATION.md), [M1.7 delegation status remediation report](docs/audits/P2_2_4_6_M1_7_DELEGATION_STATUS_REMEDIATION.md), [M1.5 child-batch integrity remediation report](docs/audits/P2_2_4_6_M1_5_CHILD_BATCH_INTEGRITY_REMEDIATION.md), [M1.3 lineage and migration assurance report](docs/audits/P2_2_4_6_M1_3_LINEAGE_MIGRATION_ASSURANCE.md), [M1.1 blocker remediation report](docs/audits/P2_2_4_6_M1_1_BLOCKER_REMEDIATION.md), [P2.2.4.6 M1 implementation report](docs/audits/P2_2_4_6_M1_CHILD_ADMISSION_IMPLEMENTATION.md), and accepted P2.2.4 architecture reports.

### M3.1 deterministic agent routing

Agent planning can use deterministic task routing for coding, research, desktop, and general requests. The API accepts `task_type` (`auto` by default) and optional required capabilities; auto classification uses a small keyword map and routes ambiguous text to the generalist. Routing considers the current enabled registry definition, its immutable fingerprint, declared specialization, tool-category capability ceiling, and the requested privacy ceiling. A generalist fallback is considered only after independently passing the same capability, registry, and privacy checks. The selected agent/version/fingerprint and a human-readable routing explanation are persisted with the task. Provider health is not probed during routing; existing provider dispatch and privacy enforcement remain authoritative. Context access stays deny-by-default, execution remains sequential, and routing does not enable child delegation or alter its explicit allowlists. See the [M3.1 routing report](docs/audits/P2_2_4_7_M3_1_INTELLIGENT_ROUTING.md).

### M3.2 bounded task decomposition

Complex requests are decomposed into a persisted, owner-scoped proposal of at most three subtasks, matching the existing M1 admission batch limit. Each item has a stable ID, validated capability requirements, a M3.1-routed agent with pinned registry version/fingerprint and effective permission/privacy snapshot, explicit dependencies, topological execution order, and expected output. Cycles, unknown dependencies/capabilities, malformed plans, credential-like task content, and unsafe assignments are rejected. Simple requests retain the existing single-task path. M3.3 adds owner-authenticated approve/reject/revoke decisions bound to the canonical plan fingerprint and append-only lifecycle events, with owner-scoped sanitized history. The desktop shows the proposal before approval and requires a separate explicit admission action; approval itself creates no child task, delegation edge, or job. The sequential worker revalidates the plan and registry before the existing atomic M1 admission transaction creates children. Emergency Stop revokes unadmitted approvals, and stale, expired, revoked, or changed plans fail closed. No parallel child execution or unrestricted recursion is enabled. See the [M3.2 decomposition report](docs/audits/P2_2_4_7_M3_2_TASK_DECOMPOSITION.md) and the [M3.3 approval and admission report](docs/audits/P2_2_4_7_M3_3_PLAN_APPROVAL_ADMISSION.md).

M3.4 executes admitted subtasks sequentially through the existing M2 worker and resumes the parent only from verified child results. M3.5 acceptance verifies the complete API-to-worker-to-parent-result lifecycle and the persisted progress/status projection, alongside the existing failure, recovery, authorization, fencing, and rollback tests. This is acceptance evidence for the single-process SQLite design, not production certification: distributed workers, parallel inference, automatic replay after uncertain side effects, and live external integrations remain unsupported. See the [M3.4 orchestration report](docs/audits/P2_2_4_7_M3_4_CONTROLLED_ORCHESTRATION.md) and the [M3.5 acceptance report](docs/audits/P2_2_4_7_M3_5_END_TO_END_ACCEPTANCE.md).

M4.4 adds owner-scoped failure classification and recovery proposals over persisted M2 execution evidence. A proposed recovery never creates a retry job or runs work: material actions require explicit recovery approval and separate admission, which reuses M4.3 to create only a revised plan proposal. That plan still requires its own approval and admission before sequential execution. Uncertain external side effects remain human-intervention-only; Emergency Stop, SecurityAuthority, permission/privacy ceilings, and M2 execution fences remain authoritative. See the [M4.4 acceptance report](docs/audits/P2_2_4_7_M4_4_INTELLIGENT_FAILURE_RECOVERY.md).

M4.5 acceptance validates the combined M2-M4 lifecycle without introducing a second engine or widening authorization. Focused and full hermetic suites verify plan/execution/provenance consistency, memory/share privacy, replanning and recovery, duplicate/concurrent requests, worker replacement, Emergency Stop, and owner isolation. This is a local sequential-SQLite acceptance result, not production certification for distributed execution, parallel inference, uncertain side-effect replay, or live external integrations. See the [M4.5 advanced intelligence acceptance report](docs/audits/P2_2_4_7_M4_5_ADVANCED_INTELLIGENCE_ACCEPTANCE.md).

## Documentation

- [PRD.md](PRD.md) — Product requirements & vision
- [TECH.md](TECH.md) — Technical architecture & API contracts
- [IMPLEMENTATION.md](IMPLEMENTATION.md) — Milestone plan
- [docs/development/environment.md](docs/development/environment.md) — Machine & tool audit
- [docs/development/PROJECT_STATUS.md](docs/development/PROJECT_STATUS.md) — Live build status
