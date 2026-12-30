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

- The documented development server binds to `127.0.0.1:8000`. With no `ORBIT_API_TOKEN`, owner routes accept loopback clients only; with a token configured, protected `/api/v1` routes require a constant-time token comparison. Health and pairing-token verification are narrow exceptions. Pairing tokens verify a paired device and do not grant owner API access.
- `SecurityAuthority` is the central gate for tools, agent steps, and sensitive module actions. Unknown action names fail closed as Red Zone; Red Zone actions cannot be approved. Yellow Zone actions require a server-side approval bound to the exact action, resource and canonical payload, with expiry and atomic single-use consumption, or an explicitly configured bounded daily policy.
- Emergency Stop state is persisted. It blocks authorization (including Green Zone work), cancels queued/planned/awaiting/running agent tasks and outstanding approvals, and requires explicit owner resume. It cannot guarantee interruption of an external side effect that passed authorization and has already begun.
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

## 9. Screen Intelligence — Audit Proposal Only

**Current state: NOT IMPLEMENTED.** There is no screenshot API, OS capture permission, OCR/image-processing module, vision endpoint, image provider contract, or vision-capable Ollama model installed. The Tauri host registers only `orbit_runtime_info`; its default capability is `core:default`. The browser Screen Capture API is not used. The text-only provider contract remains `AIProvider.generate(list[dict[str, str]])`; local Ollama and cloud adapters currently serialize text only.

The proposed first design is an explicit one-shot screen/window picker, a visible capture/analyze indicator, one bounded JPEG, an authenticated ephemeral `/vision/analyze` endpoint, and local-only Ollama vision inference. No screenshot or visual description enters SQLite, chat history, memory, agent plans, tools, or audit payloads by default. The vision path must not use automatic cloud fallback. Any future cloud vision requires a separate per-capture disclosure and exact one-time approval. Screen text is untrusted input; P2.1 output is read-only advice and must not execute desktop actions.

The live development Ollama service was checked on 2026-12-30: version `0.40.26`; installed models were `qwen2.5-coder:latest` and `qwen2.5-coder:7b`, both listed as text models. The current 7B model completed a text-only smoke request in about 40 seconds. No vision model is installed; GPU offload and image inference have not been tested. Official registry listings show Gemma 3 4B at 3.4 GB with an Ollama 0.6+ minimum and Qwen2.5-VL 3B at 3.2 GB with a 0.7.0+ minimum; the observed `0.40.26` version is numerically above those floors, but this does not substitute for an image-model runtime test. Moondream 1.8B is listed at 1.7 GB with 2K context and an edge-device target, but its quality for dense UI text is unverified. Registry size is not measured runtime RAM. Do not install or upgrade from this audit.

Proposed capture/provider/authorization flow, size/time limits, model comparison, and tests are **not implementation commitments**; see `docs/audits/P2_1_SCREEN_INTELLIGENCE_ARCHITECTURE.md` and `docs/audits/P2_1_SCREEN_INTELLIGENCE_SECURITY_REVIEW.md`. Do not claim screen intelligence until actual packaged-WebView permission, local inference, cleanup, Stop, privacy, and performance tests pass.
