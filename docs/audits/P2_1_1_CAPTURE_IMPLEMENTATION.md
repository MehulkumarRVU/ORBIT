# P2.1.1 — Capture Foundation Implementation Review

**Status:** Implemented and automated checks pass. The packaged Windows WebView2 selection/capture flow and physical screen tests are still outstanding. This phase adds capture and validation only; P2.1.2 Local Vision Integration has not started.

## Scope delivered

- A **Capture Screen** action is available in the Command Center. A click calls the WebView display-selection API directly so the browser-owned picker can request a screen/window choice for that capture.
- ORBIT reads a single frame from the selected stream. It draws once to a temporary canvas, scales the frame to at most 1920×1080, encodes JPEG at the client, then stops every stream track. There is no `MediaRecorder`, timer, background capture, or retained stream.
- The UI shows selection, capture, transfer, cancellation, and completion/error state. Its privacy notice says one frame goes to the local backend for validation and is discarded without analysis, persistence, cloud transfer, memory, or automation.
- The desktop sends raw JPEG bytes through the existing authenticated `orbitApi` transport to `POST /api/v1/screen/capture`.
- The endpoint receives a bounded in-memory body, checks `image/jpeg`, a 2 MiB byte limit, baseline JPEG marker/scan framing, and dimensions no larger than 1920×1080. It returns a receipt with `stored: false` and no image-derived content.

## Architecture and dependency decision

The existing Tauri 2 configuration was inspected: the host only registers `orbit_runtime_info`, `capabilities/default.json` grants `core:default`, and Cargo has no screen-capture plugin. The WebView Screen Capture API provides a per-request user selection path and needs no additional Tauri permission or native package in the source configuration. The implementation checks for API availability and reports unsupported/denied cases without a silent capture fallback.

The packaged WebView2 runtime is present, but its actual `getDisplayMedia()` picker behavior inside the packaged ORBIT window has **not** been exercised. The browser API is therefore a conditional adapter; if that host does not present an appropriate user-facing picker, no native alternative is introduced in this phase. A Windows Graphics Capture plugin would require a separate compatibility and approved Code Integrity review.

No Python or JavaScript dependency, native plugin, model, database schema, or Tauri capability was added. The backend endpoint is needed here as the required local transfer and strict validation boundary; it intentionally does not call an AI provider.

## Security controls

- The `/api/v1/` owner-auth middleware protects the endpoint. Existing local-loopback behavior remains when `ORBIT_API_TOKEN` is unset; configured-token mode requires the existing bearer token.
- `screen_capture` is explicitly registered as a Green Zone action. The endpoint invokes `SecurityAuthority` with `allow_daily_policy=False`, so existing emergency-stop behavior wins and no daily policy grants capture permission. It checks before reading the body and again after validation.
- Successful capture audits include only operation metadata (MIME type, byte count, width, height) through the existing append-only `ToolExecution` path. The image bytes, screenshot contents, prompts, paths, and visual text are not audited or logged.
- Image bytes are not inserted into conversations or `Memory`; no screenshot table or file is created. Tests assert no conversation/memory row is created and that audit JSON excludes the image bytes.
- No local or cloud provider, tool registry, agent orchestrator, approval creation path, or desktop automation API is called. A screenshot cannot authorize an action.
- The frontend aborts transfer on Cancel and stops all tracks in `finally`. Capture failures and cancellation clear video/canvas references and the helper drops its Blob reference. The backend clears the bounded bytearray in `finally`, including validation errors.
- Cleanup is best-effort managed-memory release, not secure zeroization. The browser/system picker cannot be programmatically dismissed by the web API once open; the UI asks the user to close the picker and immediately discards any stream returned after cancellation.

## Files changed

- `apps/desktop/src/services/screenCapture.ts` — one-frame capture abstraction, WebView adapter, cancellation and cleanup.
- `apps/desktop/src/components/ScreenCaptureControl.tsx` — visible action/status/cancel/privacy disclosure.
- `apps/desktop/src/pages/CommandView.tsx` — embeds the capture control in the current Command Center.
- `apps/desktop/src/services/api.ts` — authenticated raw JPEG transfer using the existing API client.
- `apps/desktop/src/__tests__/screenCapture.test.ts` — one-shot, cancellation, failure cleanup, and picker gating tests.
- `backend/app/api/v1/screen.py` — bounded in-memory receive, validation, SecurityAuthority checks, and discard response.
- `backend/app/main.py` — registers the endpoint router under existing `/api/v1` auth middleware.
- `backend/app/security/zones.py` — explicitly registers `screen_capture` as Green Zone.
- `backend/tests/test_screen_capture.py` — endpoint security, size/type/dimension, stop, persistence, and no-inference tests.
- `README.md`, `TECH.md`, and `docs/development/PROJECT_STATUS.md` — describe the implemented capture-only status and remaining host checks.

## Verification

| Check | Result |
|---|---:|
| Backend full suite (`python -m pytest -p no:cacheprovider -q --basetemp=./.pytest-tmp tests`) | **66 passed** |
| Desktop tests (`npm.cmd test -- --reporter=dot`) | **18 passed** across 3 files |
| TypeScript check (`tsc`, via production build) | **Passed** |
| Production frontend build (`npm.cmd run build`) | **Passed**, Vite 6.4.6; 1,590 modules transformed |
| Native Tauri build / physical Windows capture | **Not run**; WebView picker acceptance remains outstanding |

Added backend coverage checks configured-token rejection/acceptance, Emergency Stop rejection, wrong MIME, malformed/truncated JPEG framing, oversize bytes, excessive dimensions, audit metadata/no screenshot persistence, existing fail-closed unknown action behavior, and no local/cloud inference invocation. Added desktop coverage verifies exactly one picker request, one frame read, one upload, visible phase ordering, cancellation before upload, and stream stop after failures. The existing full backend suite covers P0/P1 authorization, memory, privacy, provider routing, and regressions.

These are automated tests with synthetic JPEG marker fixtures and fake capture streams. They do **not** establish actual Windows picker behavior, OS consent UI, physical monitor/window capture, multi-monitor/DPI handling, or cancel timing with a real open picker.

## Known limitations and residual risks

1. **WebView support unverified:** a packaged Tauri/WebView2 physical capture must confirm that the API opens an appropriate user-facing screen/window chooser and returns a frame. Unsupported APIs fail closed with a UI error; there is no native fallback.
2. **Picker cancellation:** the browser API does not accept an application abort signal for the OS picker. Cancel is recorded immediately, but finishing cancellation while the picker is open requires closing it; if a user picks afterward, the app immediately stops the track without uploading.
3. **JPEG decoder validation:** the backend validates marker, scan framing, MIME, and declared dimensions but does not decode compressed pixels. Since this endpoint discards the payload and no decoder/provider consumes it, no image parser is exposed downstream here. Any future image processing must add and test a suitable decode validation before use.
4. **Memory erasure:** clearing references/buffers shortens lifetime but does not guarantee secure erasure from process memory, WebView buffers, OS paging, or crash dumps.
5. **Loopback auth model:** when no API token is configured, existing ORBIT authentication accepts loopback clients by design. Token mode was regression-tested; this phase does not change the existing owner-auth model.
6. **User-selected contents:** the picker can grant access to content containing secrets or private information. ORBIT only transfers the frame to the local endpoint and discards it; users should still avoid selecting secret-bearing screens.

## P2 boundary

P2.1.1 does not include OCR, image reasoning, vision models, cloud processing, conversation attachments, persistent memory, agent context, or tool execution. P2.1.2 requires separate explicit approval before work begins.
