# ORBIT — Implementation Guide

**Version:** 0.2.0  
**Methodology:** Incremental, tested, modular milestones  
**Budget:** ₹0

## Milestones

1. **Repository & Environment Audit** — Directory tree, git init, hardware check, ADRs, `AGENTS.md`, `PROJECT_STATUS.md`.
2. **Backend Core & Database** — FastAPI app, config, logging, SQLAlchemy models, SQLite persistence, health & system stats.
3. **Hybrid AI, Memory & Tools** — Ollama provider (auto-detect installed models), optional cloud adapter, privacy-aware router, memory CRUD, allowlisted Windows tool registry & audit log.
4. **Agent Orchestrator & Productivity Hubs** — Multi-step planner/executor, Email Assistant, Freelance CRM & proposal/income tracker, Social Media Manager, Video Studio (with local `ffmpeg` rendering), Android pairing API.
5. **Desktop Command Center UI** — Tauri 2 + React + TypeScript + Tailwind CSS + Lucide with JARVIS-inspired ORBIT HUD, ambient voice orb, multilingual voice controls (EN/HI), and dedicated views for every hub.
6. **Android Companion Scaffold** — Expo React Native structure and shared API contracts in `packages/shared-contracts`.
7. **Verification & Tests** — Pytest suite for backend APIs/security/persistence, TypeScript check, Vite production build, Vitest unit tests, and status documentation.

## Rules

- Do not commit secrets or API keys.
- Prefer local-first, zero-cost implementations.
- Require confirmation gates for sensitive actions.
- Keep `PRD.md`, `TECH.md`, `IMPLEMENTATION.md`, and `docs/development/PROJECT_STATUS.md` in sync.

## Agent orchestration milestones

- M2.1-M2.5: durable, sequential delegated execution and verified parent resumption.
- M3.1-M3.3: deterministic routing, proposed decomposition, explicit approval, and separate atomic admission.
- M3.4: controlled sequential execution of admitted plans through the existing M2 worker lifecycle, with owner-scoped progress and no automatic approval or admission.
- M3.5: end-to-end reliability and security acceptance of the M2-M3 lifecycle; see the [acceptance report](docs/audits/P2_2_4_7_M3_5_END_TO_END_ACCEPTANCE.md). This is not a production-readiness certification.
- M4.1: context-aware retrieval from the existing owner-scoped SQLite memory store, with fingerprinted agent access policy, provenance, expiry/revocation, privacy-ceiling enforcement, and desktop context visibility. Retrieval is bounded lexical ranking, not semantic/vector search; current instructions remain authoritative.
