# ADR 0001: Initial ORBIT Architecture

- **Status:** Accepted
- **Date:** 2026-12-29

## Decisions

1. **Tauri 2 over Electron** — Lower memory overhead on 16 GB RAM Windows 11, native Rust security capabilities.
2. **FastAPI Modular Monolith** — Single clean Python service bound to `127.0.0.1:8000` with modular domain routers.
3. **SQLite-first Persistence** — Zero setup, ₹0 cost, portable local ownership (`backend/data/orbit.db`).
4. **Ollama-first Hybrid AI** — Local inference by default with auto-detection of installed models; optional cloud adapters (`gemini` / `openai_compatible`) strictly opt-in via env vars.
5. **Least-privilege Desktop Automation** — Allowlisted app launcher & path-scoped file tools with approval gates and `tool_executions` audit log.
6. **Local FFmpeg Video Pipeline** — Enables real MP4 generation at ₹0 using the host's installed `ffmpeg`.
