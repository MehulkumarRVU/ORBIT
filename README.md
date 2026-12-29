# ORBIT — Personal AI Operating System

A voice-first, privacy-first, hybrid local/cloud personal AI operating system for Windows 11 (with an Android companion scaffold). Built to run at **₹0** core cost using **FastAPI**, **SQLite**, **Ollama**, **React + TypeScript + Tailwind CSS**, **Tauri 2**, and **FFmpeg**.

## Capabilities

- **Command Center Chat & Voice** — Ambient JARVIS-inspired ORBIT HUD with English/Hindi voice input & output (Web Speech API) and hybrid AI routing (local Ollama + optional cloud).
- **Persistent Personal Memory** — User-controlled long-term memory (facts, preferences, projects, notes) with CRUD, search, and importance scores.
- **Desktop Automation & Audit Log** — Allowlisted Windows app launcher, safe folder search, file inspection, project analyzer, and system telemetry.
- **Agent Orchestrator** — Multi-step task planner with approval gates and execution tracking.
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

## Documentation

- [PRD.md](PRD.md) — Product requirements & vision
- [TECH.md](TECH.md) — Technical architecture & API contracts
- [IMPLEMENTATION.md](IMPLEMENTATION.md) — Milestone plan
- [docs/development/environment.md](docs/development/environment.md) — Machine & tool audit
- [docs/development/PROJECT_STATUS.md](docs/development/PROJECT_STATUS.md) — Live build status
