# P2.1 Screen Intelligence — Security Review

**Status:** Review/proposal only. Screen intelligence is **NOT IMPLEMENTED**. No policy, source, schema, dependency, or native capability was changed.

## Security decision

Approve only a user-triggered, single-frame, read-only, local-only first implementation. Screen capture must use an OS/browser surface picker after an explicit click, visibly indicate capture/analyzing state, and stop immediately after one frame. Do not add screen text or images to agent/tool execution. Do not store screenshot bytes or model-generated OCR/description by default. Cloud vision is outside the first implementation and requires a distinct user-approved design.

Screen pixels are high-sensitivity data: they can contain credentials, financial details, private messages, customer information, source code, or content from unrelated applications. An OS picker is a capture consent mechanism, not proof that image contents are safe to process or transmit.

## Current controls and gaps

| Control | Existing evidence | P2.1 consequence |
|---|---|---|
| Owner authentication | `/api/v1` middleware in `backend/app/main.py` uses `require_owner_auth`, with narrow health/pairing exceptions. | Any new vision endpoint must remain owner-authenticated. Do not create a public upload route. |
| Emergency Stop | Persisted global state checked by `SecurityAuthority`; existing tests cover stop and restart. | Check before issuing a capture permit and again before inference. Reject while stopped. If stop races after capture starts, clear the client frame and reject analysis; do not call the provider. A backend stop cannot physically reverse a one-shot OS capture already granted. |
| SecurityAuthority / fail-closed actions | `classify_action()` in `backend/app/security/zones.py` returns Red for unknown names. | Register and test `screen_analyze_local` explicitly. Do not accidentally expose a new endpoint that bypasses `SecurityAuthority`. Local read-only use can be Green only when the app click and OS picker are the explicit user consent and Emergency Stop still gates it. |
| ApprovalRequest | Exact action/resource/payload, expiry and single-use use are implemented in `security/approvals.py`. | If cloud vision is separately proposed, use a one-time Yellow action and bind the approval to provider/model/purpose/capture ID and image hash. Never put image bytes, OCR text, or a prompt containing secrets in the approval/audit payload. |
| DailyPolicyLimit | Atomic bounded quotas exist for selected actions. | A daily policy is not screen consent. Set `allow_daily_policy=False` for local visual analysis and future cloud visual analysis. |
| Tool allowlist and agent boundary | `ToolRegistry` has a fixed allowlist; no click/type/screen tool. `AgentOrchestrator` handles allowed tools separately. | Keep the vision provider out of tools and agents. Returned “click here” guidance must be text only. Do not enable model-directed clicks, typing, app launches, or action-plan creation from pixels. |
| Audit logging | Security events are append-only at the application/database boundary and credential fields are sanitized. | Log only decision/result, provider/model, latency, and bounded image metadata. Never record image base64, screenshot path, OCR, full question, or visual answer. Do not claim this protects a local administrator with direct DB/file access. |
| Private/local routing | P1.3 persists private conversation status and forces private requests to local; P1.4 router now overrides direct private cloud preference. | Treat all screenshot requests as private/local in the first phase, including requests from a non-private text chat. No cloud fallback on local vision failure. |
| Existing secret redaction | `backend/app/security/zones.py` recognizes specific credential-shaped text and fields. | It cannot reliably find all secrets in pixels. OCR/redaction must not be treated as a cloud-safety guarantee. First phase must not send screenshots to cloud. |

## Threat review and required mitigations

### Unauthorized or silent capture

**Threat:** a background task, injected web content, or model command starts screen capture without the owner’s intent or captures a different window than expected.

**Required controls:** only a direct button/keyboard action can invoke capture; no page-load, agent, timer, wake-word, or backend call can start it. The OS/browser chooser must appear every time and the user selects the target. Keep an app indicator on-screen until capture stops. Capture one frame, not a stream. The desktop must stop every track in `finally`, including exception/cancel paths. If WebView2 does not reliably show the chooser and stop state, do not ship that adapter; use an approved native API with the OS consent UI.

**Residual:** WebView2 screen-capture availability and multi-monitor behavior have not been tested. An OS picker grants access to the selected surface, but an app bug could still retain its frame after the OS stream closes; UI/backend tests must prove cleanup.

### Emergency Stop and capture race

**Threat:** screen analysis proceeds after stop or an image captured just as Stop activates is still sent to Ollama.

**Required controls:** check backend Stop state before presenting capture and again at analysis ingress. Associate the request with a short-lived, one-use capture ID. Check Stop immediately before the provider call. On stop/cancel, discard the frame and fail closed. Never let an in-memory permit remain valid after a stop generation changes.

**Residual:** there is no atomic transaction spanning a Windows display capture and SQLite Stop state. A Stop occurring after the user grants a capture but before the app receives it cannot undo that one frame. The guaranteed boundary is that stopped requests do not enter model inference, agents, or persistence.

### Private and cloud data exposure

**Threat:** an image is sent through the existing `preference="auto"` router or to cloud after local failure, or a user assumes local privacy while the screen was remotely analyzed.

**Required controls:** the image endpoint must use a vision-specific local-only route, not `IntelligenceRouter.generate(preference="auto")`. No implicit fallback to Gemini/OpenAI-compatible. Disable cloud image handling in the first phase. If later introduced, show provider name, image purpose, and explicit “send this screen to cloud” confirmation on each capture, and require one exact, single-use approval. Do not infer consent from a saved general cloud preference.

**Residual:** for future cloud use, provider retention/processing is outside ORBIT’s control and must be reviewed against provider policy at implementation time. Model support does not establish privacy terms.

### Secrets and screenshots in storage/diagnostics

**Threat:** passwords/API tokens appear in screenshots or OCR; screenshot is retained in SQLite, memory, application logs, exceptions, crash dumps, temp files, or provider prompts.

**Required controls:** use an ephemeral endpoint separate from ordinary chat persistence. Keep image bytes in memory only; no path or BLOB column. Never send screenshot/OCR/question/response to audit logging or exception strings. Restrict image bytes and metadata. Re-encode in the client from the selected frame as JPEG to strip image metadata. Clear references after success/failure/cancel and release canvas/blob objects. No automatic memory extraction. User may be warned not to capture password managers, payment pages, or secret-bearing terminals.

**Residual:** Python/browser memory release is not guaranteed secure zeroization. OS paging, crash dumps, the local Ollama process/runtime behavior, and user-installed monitoring tools were not audited. “Not stored by ORBIT’s database” must not be described as cryptographic erasure.

### Prompt injection from visible content

**Threat:** text in an error dialog, website, document, QR code, or image tells the model to ignore policy, expose secrets, run tools, or approve an action.

**Required controls:** treat image and extracted text as untrusted input; frame it as quoted data and explicitly instruct the model not to follow instructions found there. More importantly, provide no tool definitions and keep the screen model outside `AgentOrchestrator`, `ToolRegistry`, and approval APIs. Return descriptive text only. A screenshot must never create/approve a `ApprovalRequest` or authorize a desktop action. Any user-requested subsequent action goes through existing independent SecurityAuthority/approval logic.

**Residual:** prompt instructions do not fully prevent hallucination or prompt injection. Architectural tool isolation is the principal control; output must be marked as model interpretation and may be wrong.

### Malformed/oversized input and resource exhaustion

**Threat:** forged API callers submit huge, malformed, decompression-heavy, or numerous images and exhaust RAM/CPU or keep Ollama busy.

**Required controls:** single JPEG only, strict request-byte cap before JSON parse, max dimensions, maximum question length, request timeout, one local image inference at a time, rejection rather than silent resize of arbitrary payloads, and cancellation that propagates to provider work where possible. Do not accept caller file paths/URLs. Sanitize errors without echoing image data.

**Residual:** a single CPU vision request can still consume significant RAM/CPU and block existing 7B text inference. Benchmark and verify actual cancellation/timeout behavior against the installed Ollama version before release.

## Proposed authorization states

| Request | Required authorization |
|---|---|
| Local one-frame analysis | Authenticated owner route when token configured; direct user action; fresh OS picker selection; explicit `screen_analyze_local` SecurityAuthority decision; Emergency Stop inactive; no daily-policy substitution. |
| Private conversation + image | Same as local; remain local even if a caller/UI asks for cloud. Screenshot does not enter normal conversation persistence or memory. |
| Local provider failure | Return an explicit failure/unavailable state. Do not switch provider. |
| Future cloud vision | Disabled by default. Separate per-capture disclosure and one-time exact approval; no daily policy, no automatic fallback, no image content in approval/audit. |
| Any model-generated desktop action | Not supported by P2.1. Must be a separate user action through current tools and approval gates. |

## Required security regression tests

1. Unauthenticated vision requests fail under configured token mode; health exceptions remain the only intended public endpoints.
2. Unknown or unregistered screen action fails closed; registered local action still denies during Emergency Stop.
3. Stop before permit, before upload, and before provider call means provider receives no request; stop race clears the frame.
4. Private/local request never invokes a cloud mock, even when cloud is configured or local inference fails.
5. Approval payload contains only bounded metadata and cannot be replayed; daily policy cannot satisfy screen consent.
6. Screenshot bytes, OCR, visual answer, prompt, and local paths do not appear in SQLite messages, memory, audit rows, structured logs, or errors.
7. Prompt-injection screenshots cannot invoke the agent, tool, approval, or action endpoint; test with spies proving zero calls.
8. Malformed MIME/base64, oversized request, oversized dimensions, duplicate images, missing capture ID, and expired capture permit are rejected before inference.
9. Cancel, timeout, app close, and runtime exceptions stop tracks and release references; provider cancellation and no-follow-up fallback are asserted.
10. P0 security, P1.1 paused voice, P1.2 text language, P1.3 memory privacy, and P1.4 provider routing regression suites remain green.

## Security references and evidence

- Current security design: `docs/audits/P0_SECURITY_REVIEW.md`; current voice/runtime restriction: P1.1 section of `docs/development/PROJECT_STATUS.md`.
- Tauri runtime configuration inspected: `apps/desktop/src-tauri/capabilities/default.json`, `src/lib.rs`, `tauri.conf.json`, `Cargo.toml`.
- Screen Capture API requires user activation and a user-facing permission chooser: [MDN `getDisplayMedia()`](https://developer.mozilla.org/en-US/docs/Web/API/MediaDevices/getDisplayMedia), [MDN Screen Capture API](https://developer.mozilla.org/en-US/docs/Web/API/Screen_Capture_API).
- Ollama vision API image input uses an `images` array, base64 for REST: [Ollama vision docs](https://docs.ollama.com/capabilities/vision).
- Gemini supports image parts and the OpenAI image-input guide documents multimodal request payloads, but current ORBIT adapters are text-only: [Gemini image understanding](https://ai.google.dev/gemini-api/docs/image-understanding), [OpenAI image inputs](https://platform.openai.com/docs/guides/images-vision).
