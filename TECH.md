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
- `GET /memory`, `POST /memory`, `PATCH /memory/{id}`, `DELETE /memory/{id}`
- `GET /tools`, `POST /tools/execute`, `GET /tools/history`
- `POST /agent/plan`, `GET /agent/tasks`, `POST /agent/tasks/{id}/approve`, `POST /agent/tasks/{id}/execute`
- `GET/POST/PATCH/DELETE /email/drafts`, `POST /email/generate`, `POST /email/drafts/{id}/approve`
- `GET/POST/PATCH/DELETE /freelance/leads`, `POST /freelance/proposal`, `GET/POST /freelance/income`
- `GET/POST/PATCH/DELETE /social/accounts`, `GET/POST/PATCH/DELETE /social/posts`, `POST /social/generate`
- `GET/POST/PATCH/DELETE /video/projects`, `POST /video/projects/{id}/script`, `POST /video/projects/{id}/render`, `GET /video/projects/{id}/srt`
- `GET/POST/DELETE /pairing/devices` — Android pairing tokens & device registry

## 4. Security Architecture

- Development server bound strictly to `127.0.0.1:8000`.
- Explicit allowlist for Windows applications and folders.
- No arbitrary model-generated shell execution.
- Sensitive actions (app launch, email send, social publish, destructive ops) require explicit user approval status.
- Secrets read strictly from environment variables (`.env` gitignored).
- All tool executions logged in `tool_executions`.
