# ORBIT — Sprint 2 Implementation Audit & Execution Plan

**Date:** 2026-12-29
**Owner:** ORBIT project team
**Audited Version:** `0.2.0`
**Repository:** ORBIT workspace (local path omitted)
**Budget:** ₹0
**Scope:** Historical repository review against the Sprint 2 Master Development Specification. Security status below was rechecked after Sprint 2 implementation; machine-specific observations have been generalized.

---

## 1. Current Project Architecture

```text
Orbit/
├── apps/
│   ├── desktop/          # Tauri 2 + React 18 + TypeScript + Vite + Tailwind CSS + Lucide
│   │   ├── src/
│   │   │   ├── components/   # OrbitOrb.tsx, Sidebar.tsx
│   │   │   ├── hooks/        # useVoice.ts (browser Web Speech API)
│   │   │   ├── pages/        # CommandView, MemoryAndAgentsView, BusinessHubsView, VideoAndSettingsView
│   │   │   ├── services/     # api.ts (hardcoded http://127.0.0.1:8000/api/v1)
│   │   │   ├── types/        # orbit.ts
│   │   │   └── __tests__/    # orbit.test.ts (2 unit tests)
│   │   └── src-tauri/        # Cargo.toml, build.rs, lib.rs, main.rs, tauri.conf.json, capabilities/
│   └── android/          # Minimal Expo React Native scaffold (node_modules NOT installed)
├── backend/
│   ├── app/
│   │   ├── api/v1/           # health.py, chat.py, memory.py, tools_and_agents.py, hubs.py
│   │   ├── core/             # config.py, database.py, logging.py
│   │   ├── intelligence/     # base.py, local_provider.py, cloud_provider.py, router.py
│   │   ├── conversation/     # service.py
│   │   ├── memory/           # service.py
│   │   ├── agents/           # orchestrator.py
│   │   ├── tools/            # application_launcher.py, registry.py
│   │   ├── modules/          # email_service.py, freelance_service.py, social_service.py, video_service.py, pairing_service.py
│   │   ├── models/           # entities.py (12 SQLAlchemy tables)
│   │   └── schemas/          # schemas.py (Pydantic v2)
│   ├── data/orbit.db     # Local SQLite database
│   ├── tests/test_api.py # 7 pytest tests (uses StubRouter)
│   └── requirements.txt
├── packages/shared-contracts/README.md
├── docs/
│   ├── architecture/decisions/0001-initial-architecture.md
│   └── development/      # environment.md, PROJECT_STATUS.md, SPRINT_2_AUDIT.md (this file)
└── scripts/              # start-backend.ps1, start-desktop.ps1
```

### Environment Notes

Machine-specific hardware, local services, installed tool builds, environment configuration, and filesystem paths are omitted. Consult current release status and reproducible validation results rather than treating historical workstation probes as release-readiness evidence.

---

## 2. Comparison Against Master Specification

### A. Fully Implemented (Local MVP Level)

- FastAPI modular monolith with SQLite (WAL + foreign keys) and 12 SQLAlchemy ORM tables.
- Hybrid AI router interface (`OllamaProvider`, optional `CloudProvider` for Gemini / OpenAI-compatible) with privacy-aware fallback.
- Conversation & message persistence with memory context injection and EN/HI/Hinglish system prompts.
- Persistent Memory Vault CRUD + search + importance + `is_private` flag.
- Basic allowlisted tool registry (`system_status`, `list_allowed_apps`, `launch_app`, `search_files`, `analyze_project`, `get_time`) with `tool_executions` audit log table.
- Email drafts CRUD, deterministic/AI drafting, local approval status, optional SMTP send path.
- Freelance leads CRM table, status updates, AI/template proposal generator, basic ₹ income ledger.
- Social accounts registry, post drafts, AI/template post generator, approval status.
- Desktop React HUD (8 screens), animated Voice Core Orb, dark navy/cyan design, Vite production build.

### B. Partially Implemented / Unverified

| Area | What Exists | What Is Incomplete / Unverified |
|---|---|---|
| **Live Ollama Chat** | `local_provider.py` calls `/api/chat` | **Not tested live** end-to-end against `/api/v1/chat` (only `StubRouter` was tested). |
| **Voice (EN/HI/Hinglish)** | Browser Web Speech API (`useVoice.ts`) | Unverified in Tauri WebView2; no `faster-whisper` or `Piper` local engines; no waveform or telephony. |
| **Agent Orchestrator** | Single `AgentOrchestrator` with JSON/heuristic steps | No specialized 7-agent registry, no retry/recovery loop, no background execution, no shared task queue. |
| **Permission Engine** | Central `SecurityAuthority`, persistent Emergency Stop, Red / Yellow / Green Zone rules, exact server-side approvals, and atomic daily limits. | Android companion still lacks approval and Emergency Stop controls. |
| **Video Studio** | Script + SRT export + FFmpeg `lavfi` canvas render | **Not tested live** with FFmpeg; max 15s solid color canvas (not 3D/motion graphics/website mockups); not linked to CRM `lead_id`. |
| **Email Integration** | Draft generation + optional SMTP send | No IMAP/Gmail inbox read, no reply classification, no objection detection, no follow-up sequences, no AI-identity disclosure enforcement. |
| **Android Companion** | Expo `App.tsx` + `PairingService` with full-token SHA-256 storage and `/pairing/verify`. | `node_modules` not installed; no approvals or Emergency Stop on mobile. |
| **Tauri 2 Native Shell** | `src-tauri` scaffold files | Missing `icons/` directory; `cargo check` / `npm run tauri dev` **not yet verified**. |
| **Frontend API Config** | `api.ts` | Hardcoded `http://127.0.0.1:8000/api/v1`; not env-configurable for LAN/Android. |

### C. Placeholder, Missing, or Not Yet Built

1. **Specialized 7-Agent Architecture** (Executive Assistant, Business Development/Lead Gen, Email/Comm, Video/Creative, Website Dev, Project Mgmt, Finance/Contracts) — missing.
2. **Lead Discovery & Website Analysis Engine** — missing (leads are currently manual entries only).
3. **Client Acquisition 20-Step Pipeline** — missing (no prospect-to-video-to-email-to-project automation).
4. **Contracts, Quotations, Invoices & 50/50 Payment Policy** (7-day delivery target, 14-day balance deadline, UPI QR/links) — missing.
5. **Website Development Agent & Client Project Workspaces** — missing.
6. **Always-On Background Scheduler & Persistent Job Queue** — missing.
7. **Database Migrations (Alembic)** — missing (`create_all` only; unsafe for evolving schemas).
8. **Missing Desktop UI Screens (6 of 15):** Client Acquisition, Website Development, Projects, Finance, Contracts, and dedicated Audit Logs screen.
9. **Voice / Telephony (Inbound & Outbound Business Calls)** — missing.

### D. Duplicate / Minor Quality Issues

- `backend/app/tools/registry.py` and `backend/app/api/v1/health.py` both compute CPU/RAM/disk telemetry independently (minor duplication; extract shared helper later).
- `CommandView.tsx` references `voice` inside `sendMessage` callback before `useVoice` is declared (`eslint-disable-next-line react-hooks/exhaustive-deps`).
- `pytest-asyncio` and `starlette.testclient` emit deprecation warnings.
- `apps/desktop` `npm audit` reported **0 vulnerabilities** in the dependency graph during the public-release review; rerun before release.

---

## 3. Security & Technical Risks

Sprint 2 implementation and regression tests resolve several findings from the original audit. Remaining findings are listed below.

| Severity | Finding | Location | Remediation |
|---|---|---|---|
| **High** | **No Prompt Injection Defense** — untrusted inputs (emails, websites, files) are not isolated from system instructions or tool policies. | `backend/app/conversation/service.py`, `orchestrator.py` | Add clear untrusted-data delimiters, policy checks outside the LLM, and forbid LLMs from self-approving Yellow/Red actions. |
| **High** | **Loopback API requests are unauthenticated when `ORBIT_API_TOKEN` is unset.** Non-loopback requests require a configured token; when set, token comparison is constant-time. | `backend/app/security/auth.py`, `backend/app/main.py` | Set `ORBIT_API_TOKEN` before exposing the API or using the desktop integration; retain loopback-only behavior when unset. |
| **Low** | **No Alembic migrations** (`Base.metadata.create_all` won't alter existing tables). | `backend/app/core/database.py` | Add Alembic or explicit schema migration script before adding new columns. |

Verified as addressed: persistent Emergency Stop and centralized authorization; exact, single-use server-side approvals; atomic daily limits and append-only tool audit logs; safe default application allowlist and Windows Settings launch; FFmpeg UTF-8 `textfile` rendering with `expansion=none`; workspace-only default file access; full pairing-token hashes and verification; and Red Zone deny rules. Relevant regression coverage is in `backend/tests/test_security_authority.py`, `backend/tests/test_security_hardening.py`, and `backend/tests/test_api.py`.

---

## 4. Recommended Architecture Improvements

1. **Central Policy & Safety Layer (`backend/app/security/`):** `SecurityAuthority`, persistent Emergency Stop, exact server-side approvals, Red Zone deny rules, API authentication, and pairing verification are implemented. Keep future sensitive operations behind this authority rather than adding parallel authorization paths.
2. **Real Integration Test Suite:** Add opt-in live tests (`pytest -m live`) for Ollama (`qwen2.5-coder:7b`) and FFmpeg without breaking fast offline unit tests.
3. **Database Migrations:** Introduce Alembic (or lightweight versioned SQL migrations) before expanding ORM tables in Sprint 3–6.
4. **Video Studio Safety & Realism:** The renderer uses an explicit font and temporary UTF-8 `textfile=` inputs with `expansion=none`; preserve honest failure reporting. Add `lead_id` linkage to CRM and separate real MP4 rendering from future Blender/motion-graphics providers.
5. **Frontend Env Configuration & Audit Screen:** `VITE_ORBIT_API_BASE` and the Emergency Stop/approval controls are implemented. Expose a full **Audit Logs** viewer and keep API tokens out of frontend source.

---

## 5. Sprint 2 Execution Plan (Integration, Safety & Validation)

**Goal:** Make the existing ORBIT foundation genuinely verified, secure, and ready for Sprint 3 multi-agent orchestration — **without** building Sprint 3–9 features prematurely.

The task table below is the original pre-implementation plan retained for history, not a current work queue. Consult `PROJECT_STATUS.md` for current status.

### First Five Practical Tasks

| # | Task | Files Affected | Est. Effort |
|---|---|---|---|
| **1** | **Emergency Stop + Green/Yellow/Red Policy Engine + Server-Side Approvals** — Global kill switch (`"ORBIT, stop all operations."`), persistent `SystemControlState` & `ApprovalRequest` models, Red Zone deny patterns, block client-supplied `approved: true` bypass, append-only audit log enforcement. | `backend/app/security/` (new), `backend/app/models/entities.py`, `backend/app/api/v1/security.py` (new), `backend/app/tools/registry.py`, `backend/app/agents/orchestrator.py`, `backend/app/main.py` | ~2–3 hrs |
| **2** | **Security Hardening** — Fix FFmpeg `drawtext` injection (`textfile=`), tighten `ALLOWED_APPS` (remove raw shells / use `os.startfile`), tighten default `allowed_paths`, add local token-auth helper & fix `PairingService` full token hashing + `/pairing/verify`. | `backend/app/modules/video_service.py`, `backend/app/tools/application_launcher.py`, `backend/app/core/config.py`, `backend/app/modules/pairing_service.py`, `backend/app/api/v1/hubs.py` | ~1.5–2 hrs |
| **3** | **Live Integration Verification (Ollama + FFmpeg + Persistence)** — Add `backend/.env` (from `.env.example`, gitignored), run real live chat test with `qwen2.5-coder:7b` (EN + HI + Hinglish), real FFmpeg MP4 render test, and SQLite restart persistence test. Document actual latency and RAM usage on the approved test machine. | `backend/tests/test_live_integration.py` (new), `docs/development/SPRINT_2_VALIDATION.md` (new) | ~1–1.5 hrs |
| **4** | **Desktop Safety UI & Integration Fixes** — Add `VITE_ORBIT_API_BASE` config, persistent **Emergency Stop** button & banner in `App.tsx`/`Sidebar.tsx`, server-backed Approvals view/controls, fix `CommandView.tsx` hook ordering, check `npm audit` and voice STT behavior. | `apps/desktop/src/services/api.ts`, `apps/desktop/src/App.tsx`, `apps/desktop/src/components/Sidebar.tsx`, `apps/desktop/src/pages/CommandView.tsx`, `apps/desktop/src/pages/MemoryAndAgentsView.tsx` | ~1.5–2 hrs |
| **5** | **Tauri 2 Native Build Readiness** — Add placeholder/original ORBIT app icons under `apps/desktop/src-tauri/icons/`, run `cargo check` and verify `npm run tauri dev` launches cleanly on Windows 11. | `apps/desktop/src-tauri/icons/` (new), `apps/desktop/src-tauri/tauri.conf.json` (if needed) | ~1 hr |

### Dependencies Requiring Owner Approval

- **No new paid services** required for Sprint 2 (₹0).
- Optional Python packages for later Sprint 2/3 consideration (will **not** be installed without approval):
  - `alembic` (for schema migrations)
  - `slowapi` (for API rate limiting)
- Optional Android packages (`apps/android` `npm install`) deferred until Android milestone unless you approve installing them now.

### Testing Strategy

1. **Automated Unit/API Tests (`pytest -v`):** Keep existing 7 tests passing + add tests for Emergency Stop halting tools/agents/email/video, Red Zone denial, server-side approval enforcement, FFmpeg title escaping, and pairing token verification.
2. **Opt-in Live Tests (`pytest -m live`):** Real Ollama `qwen2.5-coder:7b` round-trip, real FFmpeg MP4 output existence/size verification, real SQLite persistence across engine re-init.
3. **Frontend Checks:** `npm test` (Vitest), `tsc && vite build`, `npm audit` report.
4. **Native Desktop Check:** `cargo check` in `apps/desktop/src-tauri` + manual launch verification.
5. **Honesty Check:** Update `docs/development/PROJECT_STATUS.md` with exact pass/fail outputs after every milestone.

---

## 6. Execution Status

The owner approved Sprint 2, Task 1 on 2026-12-29. Task 1 is complete and verified; see [`PROJECT_STATUS.md`](./PROJECT_STATUS.md). Sprint 2 Tasks 2–5 remain unstarted and were not included in that approval.

The original follow-up decisions below remain deferred until their related tasks are approved:

1. Keep `cmd` and `powershell` removed from the default desktop app launcher allowlist.
2. Keep lightweight SQLite schema setup and add no `alembic` dependency unless separately approved.
