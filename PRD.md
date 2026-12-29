# ORBIT — Product Requirements Document (PRD)

**Project:** ORBIT  
**Product category:** Personal AI Operating System  
**Version:** 0.2.0 (Alpha Ecosystem)  
**Status:** Active Development  
**Development environment:** Google Antigravity  
**Initial platform:** Windows 11 Desktop  
**Companion platform:** Android (Expo React Native scaffold + shared API contracts)  
**Budget:** ₹0 / minimal  
**Architecture:** Hybrid AI — Local-first (Ollama) + Optional Cloud AI

---

## 1. Product Overview

ORBIT is a voice-first, privacy-first personal AI operating system designed to operate across Windows 11 desktop and Android devices.

It combines conversational intelligence, persistent personal memory, hybrid local/cloud AI inference, desktop automation, multi-step agent orchestration, and creator/freelance productivity hubs (Email Assistant, Freelance Client Finder & CRM, Social Media Manager, and Video Studio).

ORBIT takes inspiration from fictional AI assistants such as JARVIS while establishing its own original identity, sleek HUD command-center interface, and secure local-first architecture.

## 2. Core Functional Requirements

- **FR-01 Conversational Intelligence:** Text & voice chat, conversation history, follow-ups, multilingual support (English, Hindi, Hinglish, Indian languages).
- **FR-02 Voice Interface:** Speech-to-Text, Text-to-Speech, English/Hindi voice presets, interruption controls, animated orb states (`idle`, `listening`, `thinking`, `speaking`).
- **FR-03 Hybrid AI:** Ollama local-first inference (auto-detects installed models including `qwen2.5-coder:7b`), optional cloud AI adapters (Gemini / OpenAI-compatible via env vars), privacy-aware routing, automatic local fallback.
- **FR-04 Personal Memory:** Persistent SQLite storage for conversations, messages, and user-controlled long-term memories (facts, preferences, projects, contacts, rules) with CRUD, search, and importance ranking.
- **FR-05 Desktop Automation:** Allowlisted Windows app launcher, approved folder search, safe file inspection, project analyzer, system hardware/status monitor, confirmation gates for sensitive actions, full execution audit log.
- **FR-06 Agent Orchestration:** Break multi-step objectives into trackable plans, execute allowlisted tools with approval gates, handle recoverable errors, verify completion.
- **FR-07 Android Companion:** Shared OpenAPI contracts, secure pairing token generation/revocation, Expo React Native companion scaffold.
- **FR-08 Email Assistant:** Draft emails, replies, follow-ups, templates, tone control, safe local outbox with explicit send approval and optional SMTP/Gmail configuration.
- **FR-09 Freelance & Client Finder Hub:** Lead CRM pipeline, AI proposal/pitch generator, outreach drafts, scope/pricing estimator, side-income tracker.
- **FR-10 Social Media Manager:** Connected accounts registry (safe env/OAuth config), content calendar, AI post/thread/caption/script generator for LinkedIn, X, YouTube, Instagram, approval queue.
- **FR-11 Video Studio:** AI script writer, storyboard/shot-list builder, SRT subtitle generator, local `ffmpeg` render pipeline for MP4 video creation.

## 3. Non-Functional Requirements

- **Privacy & Security:** Local-first by default, no hardcoded secrets, localhost-only backend binding, least-privilege tool allowlist, confirmation gates for sensitive actions, full audit logging.
- **Reliability:** Graceful handling of offline/missing Ollama or cloud APIs, persistent SQLite storage, clear error states, verified test suite.
- **Cost:** Core product operates at ₹0 using open-source tools and local inference.
- **Hardware Strategy:** CPU-friendly quantized inference for Windows 11 / 16 GB RAM / Intel UHD Graphics.

## 4. Acceptance Criteria

1. FastAPI backend starts cleanly on `127.0.0.1:8000` and `/api/v1/health` returns HTTP 200.
2. Desktop UI (React + Tauri 2 + Tailwind) builds cleanly and connects to backend.
3. Chat persists in SQLite across restarts and routes via hybrid AI (local Ollama + optional cloud).
4. Voice controls, memory CRUD, allowlisted tool execution, and agent planner work end-to-end.
5. Email, Freelance CRM, Social Studio, Video Studio, and Android Pairing APIs + UI screens work with real persistence.
6. Automated backend (`pytest`) and frontend (`npm run build` + `vitest`) tests pass.
