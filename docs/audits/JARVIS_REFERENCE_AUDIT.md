# JARVIS Reference Architecture Audit

**Purpose:** Source-level review of three supplied ZIP snapshots against ORBIT’s current architecture. This is an audit only; no source code from these archives was copied or executed.

## Scope and method

The archives were reviewed in place by listing their entries and reading selected implementation, UI, security, and test files. The source roots used below are:

1. `J.A.R.V.I.S-main/jarvis-assistant/` — a cross-platform Python CLI assistant.
2. `Jarvis-agent-main/` — a Windows Tkinter HUD, voice listener, and automation script.
3. `jarvis-assistant-main/` — a larger FastAPI/Claude Agent SDK service with a Next.js HUD, Tauri wrapper, skills, local voice adapters, and a background task system.

These ZIPs do not provide a reviewed commit identity in the available material, so findings describe the supplied snapshots, not a claim about upstream current state. `Jarvis-agent-main.zip` contains a `.env` entry; its contents were deliberately not opened or quoted. Archive files were not extracted into Orbit.

## Executive summary

The strongest ideas for ORBIT are architectural patterns rather than reusable code: a single microphone owner and explicit voice state; declarative capabilities paired with a server-side permission profile; restart-aware queued work; FTS-backed local recall; and a componentized, state-reactive HUD. ORBIT already has the better fit for its requirements in local-first inference, structured SQLite persistence, exact server-side approvals, an Emergency Stop, and an allowlisted tool registry.

The Windows HUD archive is visually ambitious but has the largest safety gap: model-generated actions reach keyboard/mouse automation directly, and a corner fail-safe is not an approval system. The first Python reference has useful offline/provider options, but its registered tools can directly launch commands and its “wake” loop repeatedly performs speech recognition rather than using a dedicated wake detector. The larger third reference has the best separation of skill profiles and enforcement, but it depends on Anthropic’s Claude Agent SDK/CLI and is not a local-first inference architecture. Its security gate is a useful design study, not a drop-in replacement for ORBIT’s `SecurityAuthority`.

## Repository 1 — `J.A.R.V.I.S-main`

### Architecture and voice

`jarvis/assistant.py` constructs the brain, JSON-backed memory, STT/TTS, skills registry, and daemon monitor/reminder services in one `Jarvis` object. Text, push-to-talk, and wake modes are command-line loops. `jarvis/speech.py` chooses pyttsx3 first on Windows and can fall back to Edge TTS; STT supports Google Speech Recognition, optional Vosk, and optional faster-whisper. The default language is `en-IN`; the faster-whisper call explicitly supplies `language="en"`. Wake mode repeatedly calls `listen(timeout=4)`, then searches the resulting transcript for the wake word. This is not a dedicated low-power keyword detector and can use the online Google recognizer. Speech output uses blocking `runAndWait`/playback paths; there is no comparable barge-in state machine.

### LLM, tools, and memory

`jarvis/brain.py` provides offline rules, Ollama, and OpenAI-compatible chat. It serializes available tools into a prompt and parses textual `TOOLCALL {JSON}` blocks. `assistant.py::process` invokes calls from the registry and caps the loop at four rounds. `jarvis/skills/__init__.py` is a compact decorator registry, but tool definitions have no permission metadata and `execute()` calls registered Python functions directly. In `jarvis/skills/system.py`, `open_app` builds `subprocess.Popen(f"start {app}", shell=True)` on Windows; `power` accepts `confirmed=True` as a function argument. These are examples of why a registry and confirmation wording do not by themselves provide a security boundary.

`jarvis/memory.py` stores facts, notes, reminders, and bounded chat history in one JSON document, protected by a process-local reentrant lock. It has basic word-overlap fact retrieval and no cross-process transaction or full-text index. This is simple and portable, but ORBIT’s relational SQLite model is a stronger persistence foundation.

### Vision, automation, and background work

`jarvis/vision.py` optionally captures one webcam frame with OpenCV and locally reports face count, brightness, and sharpness. `jarvis/skills/vision_skill.py` exposes it as a tool. Optional hand control (`jarvis/handtracking.py`, `jarvis/handcontrol.py`, `jarvis/skills/handcontrol.py`) uses camera landmarks and can drive cursor/volume behavior through optional packages. Camera use is opt-in by invoking the skill, but captures are saved to the configured media directory. The monitor and reminder workers in `jarvis/monitor.py` are daemon threads with stop events and periodic checks; reminder state persists in JSON, while the worker scheduling/recovery model is not a durable job queue.

The interface is primarily terminal/CLI. Tests in `tests/test_handtracking.py` use synthetic landmarks for gesture classification, then read/write a sample image. They are narrower than the assistant’s provider, memory, voice, and automation surface; the archive’s core requirements are small (`requirements.txt`) and many capabilities are optional in `requirements-optional.txt`.

### Audit judgment

Useful: offline fallback shape, lazy optional integrations, bounded tool-call loop, local camera analysis, synthetic gesture tests, and a small explicit tool registry. Do not reuse as-is: shell-based application launch, model-controlled `confirmed` flags, JSON as the primary multi-process memory store, online speech as a default wake loop, or broad Python tool execution without a policy gate.

## Repository 2 — `Jarvis-agent-main`

### Architecture, voice, and HUD

`jarvis_listener.py` opens a continuous 16 kHz `sounddevice.InputStream`, runs an `openwakeword` model in the audio callback, and invokes `pyautogui.hotkey('alt', 'space')` whenever the `jarvis` score exceeds `0.5`. It does not show a debounce/cooldown, explicit microphone permission workflow, persistent mute control, or separation between wake detection and command execution in that file.

`jarvis_ui.py` is a large, mostly monolithic Tkinter application. `JarvisHUD.update_wave` draws a multi-ring animated reactor on a timer. The same module owns microphone recognition, Edge TTS playback, screenshot capture, Windows UI Automation (`pywinauto`), mouse/keyboard automation (`pyautogui`), providers/search integrations, memory calls, task handling, and plugin loading. `speak_and_monitor` starts a separate stop-word listener while speech is playing, which demonstrates a user-visible interruption idea but couples mic arbitration to playback and has races/complexity around two microphone consumers. STT calls `recognize_google` without an explicit locale in `safe_listen`; the displayed voice and TTS path are English-centric.

### LLM, vision, tools, and memory

The module supports multiple cloud clients and retrieval integrations; `test_jarvis.py` separately demonstrates an OpenAI-compatible LM Studio endpoint at `localhost:1234`, but this is a smoke script, not evidence of a robust local-first provider router. `capture_screen` takes screenshots and encodes them for model use; `get_accessibility_tree` reads visible Windows UIA controls. `execute_hybrid_action` asks a model for JSON actions and applies clicks, typing, hotkeys, scrolls, app-opening, and navigation directly through PyAutoGUI/UIA. The action loop does not have an ORBIT-like exact action/resource approval service. PyAutoGUI’s corner fail-safe is an emergency gesture, not an authorization boundary.

`load_plugins` imports arbitrary `.py` files from `jarvis_plugins/` with `importlib` and runs their `run()` functions. That is code execution by plugin convention, with no sandbox or declared per-tool capabilities. `jarvis_memory_server.py` persists chat, notes, todos, ideas, and tasks in separate JSON files and exposes CRUD routes. It binds its Flask server to `127.0.0.1`, but adds `Access-Control-Allow-Origin: *` and has no authentication or per-route authorization; destructive routes such as clear/delete are directly callable. File persistence has no SQLite transactions or multi-process locking.

### Background work, security, and tests

The UI includes timers, scheduled reminders, and helper background threads, while `jarvis_tasks.json` is a minimal task file. The code is not a restart-safe queue with atomic claims and recovery. `test_agent.py` intentionally launches Notepad, types into it, and runs a screen-action check; it is a manual machine integration test rather than a hermetic unit suite. `test_jarvis.py` requires an available LM Studio server. The archive has no visible CI workflow. `requirements.txt` includes many optional integrations and desktop-control packages; the large `jarvis_ui.py` imports several directly, increasing setup fragility.

### Audit judgment

Useful: a dedicated local wake-word model concept, UIA as a semantic alternative to coordinate-only clicks, reactor animation, local LM Studio compatibility, and visible stop-speech behavior. Do not reuse as-is: direct LLM-to-desktop action execution, arbitrary Python plugin loading, unauthenticated JSON memory endpoints, wildcard CORS, or the monolithic dependency-heavy module.

## Repository 3 — `jarvis-assistant-main`

### Architecture and AI

`ARCHITECTURE.md` describes a FastAPI bridge with a Next.js HUD and optional Tauri shell. `runner/agent_runner.py` is a shared Claude Agent SDK harness. Skills are loaded from `skills/<name>/SKILL.md` and paired with typed `Profile` objects in `runner/profiles.py`; `runner/skills_loader.py` handles local skill loading, repository resolution, and isolated clones. `runner/llm_router.py` chooses a skill using an optional model call but rejects low-confidence or invalid choices and falls back to a deterministic router. `runner/model_router.py` (listed in the archive) handles model tiering. The actual agent runtime is Anthropic Claude Code/Agent SDK, selected from a subscription credential or API key in `runner/auth.py`; it does not provide an Ollama/local inference adapter. This is a material incompatibility with ORBIT’s ₹0 local-first default.

### Voice and interruption

`web/lib/mic.ts` is the strongest voice interaction design in the references: one shared microphone arbiter assigns the mic to a wake listener or an exclusive dictation/reply session; exclusive capture preempts wake and wake resumes afterward. Barge-in can cancel TTS. `web/lib/stt.ts` records one utterance, resamples/encodes 16 kHz mono WAV, and posts audio to the bridge. `runner/stt.py` can run local `whisper-cli` with a model path, input cap, timeout, concurrency semaphore, and vocabulary hints. If local STT is not configured, the UI retains browser SpeechRecognition. The code’s local Whisper command hardcodes English (`--language en`), so it does not satisfy Orbit’s Hindi/Hinglish target by itself.

`runner/tts.py` provides optional local Piper or hosted ElevenLabs, bounds text and concurrency, and caches audio in a bounded in-memory LRU. Hosted TTS can incur cost and transmit speech text. The architecture’s statement that the core voice path is local is conditional on Piper/Whisper being configured; source defaults can leave local STT/TTS disabled and use browser speech behavior. Wake detection itself is browser Web Speech, not local wake-word inference. The web HUD’s `Reactor.tsx` reacts to listening/streaming/speaking state and available audio levels while honoring reduced-motion preferences.

### Memory, orchestration, jobs, and security

`runner/recall.py` implements a local SQLite FTS5 index over Markdown memory and saved session transcripts, incrementally refreshed by file mtime. It returns ranked snippets and conservatively injects relevant context. `runner/memory_files.py` confines editable memory endpoints to safe `.md` basenames and applies a size limit. `runner/skills_loader.py` loads memory into selected skill prompts. This is a strong search/retrieval pattern, but differs from ORBIT’s current normalized SQLAlchemy memory records and should be considered as an additive index, not a replacement store.

`runner/scheduler.py` and `runner/tasks.py` implement a persistent JSON task ledger, serial polling, stale-task recovery after restart, per-task limits, and a result/attention queue. The current `tasks.claim()` reads a queued task and then writes `running` through separate load/save operations; it is not an atomic multi-process claim, so the design depends on one serial scheduler. `runner/agent_runner.py` routes tool calls through the Claude SDK and provides bounded budgets/timeouts. `runner/profiles.py` and `runner/permissions.py::evaluate` mechanically scope files, Git/PR, DB, and destructive actions before tool execution. Write-capable repository work is placed in isolated clones and exposed as PRs. This is a mature separation-of-capability pattern. It still relies on SDK tool mediation and contains command-shape checks for shell; text-based command checks cannot prove safety for every shell program. Its production posture is also more autonomous and cost-bearing than ORBIT’s requirements.

The web app has componentized chat, memory, task, approval, reactor, and streaming UI. `web/lib/stream.ts` parses SSE with handling for chunk boundaries, cancellation, and malformed frames. The optional Tauri shell is accompanied by macOS LaunchAgent/sidecar scripts; its packaging path is not a Windows-native reference for ORBIT. `tests/test_permissions.py`, `tests/test_stt.py`, and `tests/test_tts.py` exercise pure security decisions and mocked voice provider behavior. `.github/workflows/tests.yml` runs Python tests and a web build on Ubuntu. This gives the best reliability/testing pattern of the three archives, while not proving Windows/Tauri behavior.

### Audit judgment

Useful: explicit skill profiles, a single enforcement callback, isolated write workspaces, one-mic arbitration, local voice adapters with bounded resource use, persistent task recovery, FTS5 recall, streaming component boundaries, and CI coverage. Do not transplant: Claude SDK as ORBIT’s core, its subscription/API credential assumptions, its autonomous PR/workflow policies, or its task JSON/Markdown data layout in place of ORBIT’s SQLite models and SecurityAuthority.

## Cross-repository capability matrix

| Dimension | Reference 1 | Reference 2 | Reference 3 | ORBIT today |
|---|---|---|---|---|
| Speech input/output | Google/Vosk/Whisper; pyttsx3/Edge TTS; mostly blocking | Google STT, Edge TTS, separate stop listener | Browser wake/dictation plus optional local Whisper/Piper or hosted ElevenLabs | Browser Web Speech STT and speechSynthesis; explicit user-started capture; English/Hindi locale selection; no local STT guarantee or wake word |
| Wake/interruption | Wake by repeated transcript recognition; no barge-in design | openWakeWord trigger; stop-word listener during TTS | Shared mic arbiter; barge-in cancels TTS; wake still browser recognition | Push-to-talk/stop-speech only; no wake detector or mic arbiter |
| Multilingual | Default en-IN; Whisper hardcoded English | English-centric TTS; recognizer locale not explicitly set in shown call | Local Whisper hardcoded English; voice config not a multilingual solution | `en-IN`/`hi-IN` selection; no tested Hinglish/local-model speech pipeline |
| AI/local inference | Offline rules, Ollama, OpenAI-compatible | Many remote providers; LM Studio only in a smoke script | Claude Agent SDK/CLI, cloud credential required | Ollama local-first + optional cloud adapter and local fallback |
| Agent/tool calls | Prompt-described textual JSON tool calls, capped at four rounds | Model JSON controls direct UI actions | SDK tool loop, skill routing, typed profiles and budgets | Planner plus fixed allowlisted tools; max six sanitized steps; server authority/approvals |
| Persistent memory | Thread-locked JSON | Separate JSON files and unauthenticated Flask CRUD | Markdown memory + SQLite FTS5 over memory/transcripts | SQLAlchemy SQLite models, CRUD, tags/importance, overlap retrieval; no FTS index |
| Screen/camera vision | Optional local webcam frame analysis; gesture camera | Screenshot + Windows UIA + direct coordinate automation | No general camera/screen-control subsystem found in reviewed tree | No camera/screen vision; bounded project/file inspection only |
| Windows automation | Cross-platform app/system skills, includes unsafe shell launch path | PyAutoGUI and pywinauto broad control | Main security profiles are repo/DB skills; macOS automation skill, not a Windows controller | Windows app allowlist, safe path inspection, system status; no arbitrary keyboard/mouse |
| HUD/UI | Terminal | Tkinter animated reactor | Next.js component HUD, SSE, reactor and drawers | React/Vite/Tailwind HUD with orb and hub views; Tauri scaffold, native build blocked per status |
| Background tasks | Daemon monitor/reminder threads | Timers/threads plus simple task JSON | Persistent task ledger, serial scheduler, recovery, attention queue | No persistent general job queue; plans execute through API requests |
| Plugins/skills | Decorated Python registry; unrestricted function execution | Imports arbitrary plugin modules | Markdown skill + typed Profile + callback gate | Static server-side ToolSpec registry and SecurityAuthority; no dynamic plugin loader |
| Security | No central gate; model/tool argument can express confirmation | No central approval gate; memory API unauthenticated and broad CORS | Strong file/DB/action profiles and audit, but SDK/shell boundary and cloud dependency | Strongest fit: central zones, exact single-use approvals, Emergency Stop, API token, append-only audit |
| Tests/reliability | Small synthetic hand tracking test; optional dependencies | Hardware/provider smoke scripts; no visible CI | Broad unit suite and Linux CI/web build | Backend API/security tests and frontend tests/build; native Tauri blocked; voice/multilingual tests are limited |

## Source references by repository

This report’s claims are based on implementation files, not README claims alone.

- **Reference 1:** `jarvis/assistant.py`, `jarvis/speech.py`, `jarvis/brain.py`, `jarvis/memory.py`, `jarvis/monitor.py`, `jarvis/skills/__init__.py`, `jarvis/skills/system.py`, `jarvis/vision.py`, `jarvis/skills/vision_skill.py`, `jarvis/handtracking.py`, `jarvis/handcontrol.py`, `requirements.txt`, `requirements-optional.txt`, `tests/test_handtracking.py`.
- **Reference 2:** `jarvis_listener.py`, `jarvis_ui.py`, `jarvis_memory_server.py`, `jarvis_plugins/system_info.py`, `jarvis_tasks.json`, `requirements.txt`, `test_agent.py`, `test_jarvis.py`.
- **Reference 3:** `runner/agent_runner.py`, `runner/auth.py`, `runner/llm_router.py`, `runner/model_router.py`, `runner/profiles.py`, `runner/permissions.py`, `runner/skills_loader.py`, `runner/recall.py`, `runner/memory_files.py`, `runner/scheduler.py`, `runner/tasks.py`, `runner/stt.py`, `runner/tts.py`, `web/lib/mic.ts`, `web/lib/stt.ts`, `web/lib/voice.ts`, `web/lib/stream.ts`, `web/components/Reactor.tsx`, `tests/test_permissions.py`, `tests/test_stt.py`, `tests/test_tts.py`, `.github/workflows/tests.yml`, `desktop/src-tauri/`.
- **ORBIT:** `backend/app/intelligence/{router.py,local_provider.py,cloud_provider.py}`, `backend/app/agents/orchestrator.py`, `backend/app/tools/{registry.py,application_launcher.py}`, `backend/app/security/{authority.py,approvals.py,zones.py,emergency_stop.py,auth.py}`, `backend/app/memory/service.py`, `backend/app/models/entities.py`, `backend/app/api/v1/`, `apps/desktop/src/hooks/useVoice.ts`, `apps/desktop/src/components/OrbitOrb.tsx`, `apps/desktop/src/pages/`, and `docs/development/PROJECT_STATUS.md`.

For Orbit-specific gaps and recommendations, see [ORBIT Feature Gap Analysis](ORBIT_FEATURE_GAP_ANALYSIS.md) and [ORBIT Architecture Recommendations](ORBIT_ARCHITECTURE_RECOMMENDATIONS.md).
