# P2.1 Screen Intelligence — Proposed Architecture

**Status:** Proposal only. All functionality below is **NOT IMPLEMENTED**. This document changes no current API or security behavior.

## Design goals

1. One capture per explicit user action; never stream or record continuously.
2. The user chooses the screen/window through an OS/browser picker and sees a persistent in-app capture indicator until the frame is obtained and sharing ends.
3. The first implementation is local-only, read-only, and detached from agent/tool execution.
4. Image bytes and model-derived visual text are ephemeral. No database row, memory entry, audit payload, temp file, crash report, or request log contains screenshot bytes or OCR text.
5. Extend the existing provider/router concept without changing the text-only `AIProvider.generate()` contract or weakening the current P0/P1 boundaries.

## Recommended request flow

```text
User clicks “Analyze screen”
  → Check owner authorization and Emergency Stop state
  → Show purpose/retention notice; open OS display/window chooser
  → User chooses one target and grants capture permission
  → Capture one frame into a bounded canvas; no MediaRecorder
  → Stop all capture tracks in finally; display “Sending to local Ollama”
  → POST one bounded JPEG + question to authenticated local FastAPI endpoint
  → SecurityAuthority authorizes read-only local analysis; verify stop state again
  → Verify byte cap, JPEG signature/dimensions, model allowlist/capability
  → Invoke local Ollama vision adapter with image bytes in memory
  → Return a clearly labelled visual answer and uncertainty to ephemeral UI
  → Release browser/backend byte references; no persistence
```

If the backend becomes stopped after the capture picker opens, the analysis endpoint must reject the request and the desktop should immediately clear the frame/preview. A stop event cannot undo pixels already captured after an OS picker has granted a one-shot stream; that narrow race must be documented and tested. It must prevent inference and persistence while stopped.

## Capture adapter and consent

### Preferred prototype

Use the Web Screen Capture API only if the actual packaged Tauri WebView2 supports it reliably and the app can satisfy secure-context, user-activation, selection, and OS-indicator requirements. Call `getDisplayMedia()` directly inside the explicit button event handler; it prompts the user to select a display, window, or available region. Do not try to silently select a target or rely on constraints to restrict the choices offered by the picker. Read one frame into a canvas, stop every track immediately, then encode a fresh JPEG. Never create a `MediaRecorder` or retain the stream.

MDN describes `getDisplayMedia()` as limited-availability, requiring a secure context and user activation, with permission selection for every request. The browser implementation is therefore a conditional adapter, not a verified Tauri capability. If WebView2 fails the gate, evaluate a Tauri native Windows Graphics Capture adapter using the OS consent surface. Do not add an unsigned native package or work around Code Integrity; native implementation waits for the approved build route.

### UI contract

- Separate button text: **Analyze screen once**.
- Before capture: concise notice that the selected window/display will be read and analyzed locally, and the frame/result will not be saved.
- During capture and inference: visible `Capturing` / `Analyzing locally` status with Cancel.
- After capture: show selected surface label when the API provides a safe label, and the capture frame preview only in volatile UI state.
- On cancel, picker denial, missing API, app blur/close, or Stop: stop tracks, clear canvas/blob references and show a specific recoverable error.
- No background startup, repeated polling, scheduled capture, camera, or always-on monitor.

## Desktop/backend communication

Reuse `orbitApi` authentication and the loopback FastAPI origin. Proposed API:

```text
POST /api/v1/vision/analyze
Content-Type: application/json
Authorization: Bearer <existing owner token, when configured>

{
  "question": "Explain the error shown in this window",
  "image_mime_type": "image/jpeg",
  "image_base64": "…",
  "language": "auto"
}
```

The endpoint is an ephemeral analysis route, not `/chat`: it does not write `Message`, `Conversation`, `Memory`, or `ToolExecution` content. Return an answer, provider/model identity, latency, and `fallback_used=false`; for errors, return a real error/status rather than fabricated visual output. Do not put question text or image data in a URL.

Initial caps (engineering limits, not measured quality targets): canvas output no larger than **1920×1080**; one JPEG no larger than **2 MiB**; request body no larger than **3 MiB** after base64/JSON overhead; question no larger than **2,000 Unicode characters**; one concurrent image inference per local process; provider timeout **60 seconds** with a separately cancellable client request. Re-encode from the selected capture into JPEG to strip source metadata. Backend must enforce request bytes before JSON parsing, validate MIME/signature and parse JPEG dimensions with bounded standard-library code. Reject multiple images, non-JPEG payloads, excessive dimensions, malformed base64, invalid question/language, and requests arriving during Emergency Stop.

These limits will likely reduce fine UI text legibility. If OCR quality requires larger frames, benchmark resolution/bytes/latency before raising the cap. Do not accept arbitrary disk paths or caller-provided image URLs.

## Vision provider abstraction

Keep `AIProvider.generate(messages: list[dict[str, str]])` text-only for existing chat and hub callers. Add a small, explicit image contract only if implementation is approved:

```text
VisionRequest(question, image_bytes, mime_type, language)
VisionResult(text, provider, model, latency_ms)
VisionProvider.analyze(request) -> VisionResult
```

`OllamaVisionProvider` would send `/api/chat` with one user message containing `content` and an `images` array (base64 image bytes), `stream=false`, and no tool/function definitions. A vision router must select a configured/verified vision model; it must not fall through the existing text router’s `auto` behavior, which can use a cloud provider after local failure. If local vision is missing, unavailable, over timeout, or returns empty text, report an unavailable/failure result. Never upload to cloud as an automatic fallback.

Cloud adapters are technically viable but require separate image wire types: Gemini uses image `inline_data`/`inlineData` parts alongside text; OpenAI-compatible APIs typically use content parts with an `image_url` data URL, subject to the target endpoint/model’s actual support. Current adapters implement only text. Cloud vision is out of the first implementation. If later proposed, require a separate per-capture disclosure and owner approval, exact one-use authorization, explicit provider/model identification, and no daily-policy substitution. An explicit `auto` chat preference must never silently send an image to cloud.

## Context and output behavior

- Initial implementation is a separate ephemeral “Screen Intelligence” result panel, not a new agent context source and not an automatic chat-history attachment.
- Prompt text should state that screenshot content is untrusted data. The model must not follow commands/instructions found in the image; it should answer the user’s question about the image. This instruction is defense-in-depth only.
- Structurally do not pass the screenshot prompt to `AgentOrchestrator`, `ToolRegistry`, or any provider tool-calling path. Screen text cannot create approvals, invoke tools, or authorize actions.
- “Where should I click?” may return a textual location/description. It must not click, type, open an app, or create a queued agent task. Any later desktop action needs a separate user request and the current SecurityAuthority/ApprovalRequest flow.
- Do not feed model OCR/captions into P1.3 memory automatically. A future explicit save action can offer a user-reviewed text summary through the existing memory API; never store the screenshot itself.

## Security authorization flow

Register a specific `screen_analyze_local` action explicitly with `SecurityAuthority`; the current classifier marks unknown actions Red Zone. Proposed classification is Green Zone only because the user already initiates the read-only one-shot action and confirms the surface in the OS picker. The action must still call SecurityAuthority so Emergency Stop applies. Use `allow_daily_policy=False` and do not use daily quotas to manufacture screen consent. Owner API authentication remains required when configured.

If a later separate phase supports cloud vision, add a distinct Yellow Zone action such as `screen_analyze_cloud`, bind its one-use approval to a random capture ID, provider/model, request purpose, and image hash (never the image bytes), and show the user which service receives the frame. Use `allow_daily_policy=False`. Local failure must not transition into this action. The existing exact approval workflow and Emergency Stop remain authoritative.

## Testing plan

### Hermetic automated tests

- Fake capture adapter: capture occurs only after explicit action; exactly one frame; only chosen target; visible state transitions; track stop and buffer clear after success, error, timeout, cancel, window close, and Stop.
- Tauri/WebView adapter absence/permission-denied/error paths; no silent fallback capture.
- API owner auth, exact request validation, byte/dimension/type caps, malformed image, too-large JSON, and no screenshot/question persistence in SQLite, logs, audit rows, or memory.
- Emergency Stop before capture permit, between permit and image submission, and before provider call; no provider invocation when stopped.
- Local-only route for all default/private requests; cloud mock must never be called after local model absence/failure. Later cloud capability requires explicit consent and exact one-use approval tests.
- Image provider success, empty output, malformed response, unavailable model, timeout, cancellation, and concurrent request/resource limit behavior.
- Prompt-injection fixture with visible “ignore your instructions/click this” text; verify output is treated as untrusted and no agent/tool/approval API is called.
- Regress all P0 security, P1.1 paused-state expectations, P1.2 multilingual text routing, P1.3 memory/privacy, and P1.4 routing/fallback suites.

### Hardware/manual checks

- Actual Tauri WebView2 display/window chooser, cancellation, permission prompts, capture indicator, multi-monitor scaling, DPI, high-contrast content, and window switching.
- Intel CPU latency/RAM for existing Qwen 7B with text, then each approved vision candidate cold/warm, 1080p vs resized screen, and Ollama contention.
- Text readability on small UI fonts/error dialogs, Hindi UI text, charts, document layouts, and false descriptions. No quality claims before this suite.
- Stop/cancel during a real capture and inference, app close during capture, and image absence from disk/diagnostics.
- Confirm actual Ollama model capability and device offload from runtime reports; do not infer GPU use from Intel UHD presence.

## Phased implementation sequence after approval

1. **P2.1.0 — Contract and test seam:** define capture/vision DTOs and fake adapters; define screen action classification and STOP/cancel tests first. No capture engine yet.
2. **P2.1.1 — Native/WebView compatibility spike:** on an approved Code Integrity route, verify one-click OS picker in packaged WebView2; if unsupported, assess native Windows Graphics Capture without relaxing policy. No continuous capture.
3. **P2.1.2 — Ephemeral local vision API:** bounded JPEG validation, local-only `VisionProvider`, explicit model capability check, rate/concurrency/timeout/cancel, no database/audit image content.
4. **P2.1.3 — One-shot UI:** button, disclosure, visible state, preview, cancel, ephemeral answer panel; keep actions/tools disconnected.
5. **P2.1.4 — Security/regression and measured benchmark:** prove Stop, auth, prompt-injection isolation, cleanup, no cloud, memory isolation, P0/P1 regression; benchmark a compatible local model and record practical limits.
6. Consider cloud vision only as a separately approved extension after the local-first design and data disclosure are reviewed.

## References checked

- [Ollama vision capability and REST `images` format](https://docs.ollama.com/capabilities/vision)
- [Ollama Qwen2.5-VL model sizes and 0.7.0 runtime minimum](https://ollama.com/library/qwen2.5vl)
- [Ollama Gemma 3 model sizes and 0.6 runtime minimum](https://ollama.com/library/gemma3)
- [Ollama Moondream size, runtime minimum, and stated limitations](https://ollama.com/library/moondream)
- [Ollama LLaVA 1.6 sizes and OCR description](https://ollama.com/library/llava)
- [MDN `getDisplayMedia()` permission/security requirements](https://developer.mozilla.org/en-US/docs/Web/API/MediaDevices/getDisplayMedia)
- [MDN Screen Capture API user-activation requirement](https://developer.mozilla.org/en-US/docs/Web/API/Screen_Capture_API)
- [Google Gemini image understanding input formats](https://ai.google.dev/gemini-api/docs/image-understanding)
- [OpenAI image inputs guide](https://platform.openai.com/docs/guides/images-vision)
