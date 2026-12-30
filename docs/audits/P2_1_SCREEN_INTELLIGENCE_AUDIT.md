# P2.1 Screen Intelligence — Architecture, Security, and Readiness Audit

**Phase:** Audit only. Screen intelligence is **NOT IMPLEMENTED**. No application source code, schema, dependencies, models, or security behavior were changed for this audit.

## Executive findings

- ORBIT has no screenshot capture implementation, screen permission, OCR pipeline, image endpoint, or visual context tool.
- Desktop is a Tauri 2 shell with a React/Vite UI. Its only registered Rust command is `orbit_runtime_info`; its only configured capability permission is `core:default`. No screenshot plugin/native API is configured. No `getDisplayMedia`, `desktopCapturer`, or equivalent capture call exists in application source.
- The existing provider abstraction is text-only. `AIProvider.generate()` accepts `list[dict[str, str]]`. Ollama receives `messages` without `images`; Gemini builds text-only parts; OpenAI-compatible sends text-only messages.
- Ollama itself supports image input through an `images` array for vision models, but ORBIT’s live Ollama server is version **0.40.26** and its `/api/tags` response contains only `qwen2.5-coder:latest` and `qwen2.5-coder:7b`. Neither is listed as vision capable. No image model was installed or downloaded.
- A live non-vision local generation smoke check succeeded in 39.9 seconds on `qwen2.5-coder:7b`. That is evidence of a working text path and a warning about latency, not a screen model benchmark.
- Existing chat persistence stores message text. `Memory` stores text/tags and metadata, not images. Existing memory extraction is explicit and skips private conversations. A separate ephemeral vision request should preserve those properties and should not write screenshots, OCR, or vision-generated descriptions to message history or memory by default.
- The safest first implementation is a one-frame, user-triggered, local-only analysis path with no agent tools and no desktop action execution. Cloud vision should be a separate opt-in with explicit per-capture disclosure and approval; local-to-cloud fallback must be prohibited for image requests.

## Actual repository capabilities

| Question | Finding and inspected files |
|---|---|
| Is screenshot capture present? | No. Search of application source found no screenshot, desktop capture, or screen-sharing API. `apps/desktop/src-tauri/src/lib.rs` registers only `orbit_runtime_info`. `apps/desktop/src-tauri/capabilities/default.json` allows only `core:default`. `apps/desktop/src-tauri/Cargo.toml` has no capture plugin/dependency. `apps/desktop/src/services/api.ts` has no vision or image request method. |
| Can desktop/browser access screen content now? | No application call does so. The browser Screen Capture API (`getDisplayMedia`) is not used. Its browser/platform support is limited; it requires secure context, transient user activation, and user selection/permission each time. Tauri WebView2 behavior has not been verified. |
| Is image processing present? | No screenshot/OCR/image-preprocessing module or image payload contract was found. The existing video module handles authored media rendering, not desktop screenshots or image understanding. |
| Does the provider abstraction accept images? | No. `backend/app/intelligence/base.py:AIProvider.generate`, `backend/app/intelligence/local_provider.py:OllamaProvider.generate`, and both methods in `backend/app/intelligence/cloud_provider.py` currently accept/serialize text-only messages. |
| Does Ollama support a suitable vision path? | Ollama’s current REST API supports image bytes as base64 values in a message `images` array, but ORBIT’s installed model list contains only Qwen coder text models. ORBIT does not detect or route to vision-capable models. The live Ollama API reports version `0.40.26`. |
| Do cloud providers support image analysis? | The upstream providers support image input through their respective multimodal formats, but ORBIT’s Gemini adapter currently builds only text `parts`; its OpenAI-compatible adapter sends only text `messages`. Neither is implemented as vision in ORBIT. |
| Is consent/permission already present? | Existing UI has backend auth and security controls, not screen-capture permission. Tauri capability is `core:default`; no capture permission is present. Browser `getDisplayMedia` would supply a per-call user picker where supported, but availability in the packaged WebView is unverified. |
| Can agents consume visual context safely? | No image interface is present in `ToolRegistry` or `AgentOrchestrator`. The allowlist in `backend/app/tools/registry.py` contains system status, app listing/launch, file search, project analysis, and time. `SecurityAuthority` fails closed for unknown action names. No click/type/screen-control tool exists. |
| Can memory retain useful visual context without screenshots? | Existing memory supports text content, categories, tags, privacy, and provenance (`backend/app/models/entities.py`, `backend/app/memory/service.py`). The safest initial screen feature should keep both image and vision output out of persistent conversation/memory. A later explicit “save this summary” action could use the existing memory service with user review, but is outside the first screen implementation. |

## Relevant implementation surfaces

- Desktop host and least privilege: `apps/desktop/src-tauri/src/lib.rs`, `src/main.rs`, `tauri.conf.json`, `capabilities/default.json`, `Cargo.toml`.
- Frontend communication and HUD: `apps/desktop/src/services/api.ts`, `pages/CommandView.tsx`, `components/Sidebar.tsx`, `App.tsx`.
- Text provider contract and routing: `backend/app/intelligence/base.py`, `local_provider.py`, `cloud_provider.py`, `router.py`.
- Chat privacy/persistence: `backend/app/conversation/service.py`, `api/v1/chat.py`, `models/entities.py`, `schemas/schemas.py`.
- Authorization and Emergency Stop: `backend/app/security/zones.py`, `authority.py`, `approvals.py`, `emergency_stop.py`.
- Tool/agent boundary: `backend/app/tools/registry.py`, `backend/app/agents/orchestrator.py`, `backend/app/api/v1/tools_and_agents.py`.
- Existing test bases: `backend/tests/test_api.py`, `test_security_authority.py`, `test_security_hardening.py`, `test_intelligence_reliability.py`; desktop `apps/desktop/src/__tests__/orbit.test.ts` and `voiceCore.test.ts`.

## Model and hardware assessment

The hardware inventory in `docs/development/environment.md` is Windows 11 x64, Intel Core i5-10210U, 16 GB RAM, and Intel UHD integrated graphics. No dedicated GPU was identified. No vision model is currently installed. Ollama `/api/ps` showed no loaded model when checked after the text smoke request, so GPU offload was not verified. Plan for CPU inference until an approved local benchmark proves otherwise.

Current official Ollama library metadata (checked 2026-12-30):

| Candidate | Published Ollama size / capability | Fit and caveat |
|---|---|---|
| `moondream:1.8b` | 1.7 GB, 2K context; model card calls it an edge-oriented vision-language model and notes possible difficulty with intricate/nuanced instructions. Requires Ollama 0.1.33+. | Most plausible compatibility/footprint candidate for a first local smoke test against the installed 0.40.26 runtime. OCR and dense desktop UI quality are not established; the 2K context and its stated limitations may be poor for small UI text. |
| `llava:7b` | 4.7 GB, 32K context; LLaVA 1.6 notes OCR improvements and higher-resolution layouts. | Similar weight class to the currently installed 7B text model; likely significant CPU latency and memory contention. Library page does not state a current minimum Ollama version; verify runtime compatibility before selecting. |
| `gemma3:4b` | 3.4 GB, 128K context, text+image; official model page says Ollama 0.6+. | Attractive document/UI candidate. The observed `0.40.26` runtime is numerically above the stated floor, but actual model/API compatibility and CPU performance are unverified. |
| `qwen2.5vl:3b` | 3.2 GB, 125K context, text+image; official page says Ollama 0.7.0+. | Strong candidate for text, charts, icons, layouts, and structured visual localization. The observed runtime version is numerically above the stated floor, but actual model/API compatibility and CPU performance are unverified. Do not treat current `qwen2.5-coder:7b` as a vision substitute. |

The observed runtime version `0.40.26` is numerically above the registry-listed minimums `0.6` and `0.7.0`; these minimums alone do not prove the locally installed runtime/model package works. Actual image support, registry pull, and inference were not tested. These are registry download sizes, not measured RAM requirements. Inference memory also depends on runtime, quantization, context, image resolution/patching, and CPU/GPU offload. The existing text model took about 40 seconds for a tiny exact-response test; visual understanding may take longer. A practical first benchmark is `qwen2.5vl:3b` for UI/document text/layout capability, compared with `moondream:1.8b` for lower published footprint. Neither should be selected for production before screen OCR/UI tests. New models were not downloaded.

## Architecture direction

The proposed design, security boundary, test plan, and implementation sequence are detailed in:

- `docs/audits/P2_1_SCREEN_INTELLIGENCE_ARCHITECTURE.md`
- `docs/audits/P2_1_SCREEN_INTELLIGENCE_SECURITY_REVIEW.md`

Top-level direction: explicit single-frame OS/user selection, app-level visible capture state, bounded JPEG transfer, in-memory local inference, immediate stream stop and buffer release, ephemeral result UI, no screenshot persistence, and no automatic action/tool execution.

## Verification performed for this audit

- Read the pasted task and inspected the actual Tauri host/capability/configuration, frontend APIs, provider implementations, chat/memory models/services, tool registry, agent orchestrator, SecurityAuthority, Emergency Stop, and existing tests.
- Searched application source for capture APIs, screenshots, image/OCR/vision modules, and image payloads. Search matches were documentation references or unrelated CSS/media assets; no current implementation was found.
- Checked live Ollama `/api/version`, `/api/tags`, and `/api/ps` endpoints. Version was `0.40.26`; installed models were `qwen2.5-coder:latest` and `qwen2.5-coder:7b`; no model was loaded at the later `/api/ps` check.
- Ran one harmless local text-only generation request with `qwen2.5-coder:7b`; it returned the exact expected response in 39.9 seconds. This did not test vision, GPU use, OCR, or image privacy.
- Browsed current official Ollama vision/API and model library documentation, and MDN Screen Capture API requirements. Links are included in the architecture document.
- No application tests were run for this documentation-only audit because no application source was changed. No capture, model, cloud, or native host was installed or invoked.

## Recommendation

Proceed only after approval with an opt-in local-only prototype, and make a successful manual capture/vision benchmark on the actual Tauri WebView a gate before expanding. Keep screen output read-only. Do not add screen text to agents or tool arguments. Do not enable cloud image routing until its explicit approval, disclosure, and data-handling design are separately reviewed.
