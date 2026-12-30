# P1.4 Testing and Reliability Review

**Status:** Complete. P2 has not started.

## Summary

P1.4 added hermetic tests around AI provider routing and failures, startup lifecycle, API failure recovery, private routing, and desktop transport/cancellation behavior. It also closed two defects found during the audit: direct router calls could send a private request to cloud when explicitly asked, and Gemini request exceptions could include the query-string API key in their message. Private requests now always stay local; provider exceptions expose only the exception class. Local-only offline messages now state that local inference failed and do not recommend cloud setup.

The existing architecture remains in place. No dependencies, external test infrastructure, or Code Integrity changes were introduced.

## Audit coverage and source areas

| Area | Existing / changed source | Verification added or found |
|---|---|---|
| API errors and auth | `backend/app/main.py`, `backend/app/security/auth.py`, `backend/app/api/v1/*` | Existing owner-auth/authorization integration tests; new private inference failure API regression; desktop checks HTTP and transport errors. |
| Provider health and routing | `backend/app/intelligence/router.py`, `local_provider.py`, `cloud_provider.py`, `backend/app/api/v1/health.py` | New routing tests for local-first, cloud fallback, cloud failure, private routing, missing providers, empty output, local health error, and secret-safe cloud errors. A real local Ollama health probe and one generation smoke test were also run. |
| Conversation and memory privacy | `backend/app/conversation/service.py`, `backend/app/memory/service.py` | Existing tests cover private conversation latching, local routing, memory eligibility, no private extraction, and SQLite persistence. New API test verifies provider failure cannot redirect private context to cloud. |
| SQLite and lifecycle | `backend/app/core/database.py`, `backend/app/main.py` | Existing temporary SQLite migration/restart, conversation persistence, Emergency Stop persistence, audit, and approval tests; new lifespan startup/shutdown and startup-failure tests. |
| Security controls | `backend/app/security/authority.py`, `approvals.py`, `emergency_stop.py`, `backend/tests/test_security_authority.py` | Existing tests cover owner boundaries, exact approval use, concurrent single-use approval and daily policy consumption, Emergency Stop, and append-only audit behavior. |
| Desktop API and voice | `apps/desktop/src/services/api.ts`, `hooks/useVoice.ts`, `hooks/voiceCore.ts`, `pages/CommandView.tsx` | Existing voice helper tests; new API outage/recovery and response-body interruption/cancellation tests. |
| Desktop navigation and UI lifecycle | `apps/desktop/src/App.tsx`, `components/Sidebar.tsx`, page components | Source review only. The test environment has no DOM, browser, WebView, or E2E runner, so navigation, visual loading/recovery states, and actual component interaction are not automated here. |

## Changes made

### Provider routing and failure handling

- A private request now unconditionally uses the local provider, including when a caller passes `preference="cloud"`. This matches the P1.3 conversation boundary at the router layer as well.
- An explicit cloud preference with no configured cloud provider returns a local result with `fallback_used=true`; the routing metadata no longer suggests the cloud selection succeeded.
- Cloud provider failures still fall back to local inference. If all eligible providers fail, the response uses `provider="offline_template"` and `fallback_used=true`, making the result distinguishable from model output.
- Private/local offline text now tells the user to check local Ollama and notes that the request stayed local. It does not imply that enabling cloud would satisfy a local-only request.
- Gemini and OpenAI-compatible exception messages now retain the exception class but omit exception text, which can contain request URLs, query parameters, response bodies, or configured credentials.

### Desktop API recovery

- Errors while reading a response body now become a safe `ApiError` and publish the standard API error event.
- If the request signal was aborted while reading the body, the client preserves `AbortError` semantics and does not report a backend outage.
- The client can issue a later request successfully after a connection failure; recovery does not require reloading the module or app.

## Test organization and coverage summary

- **Unit-level:** provider routing and response validation, language helpers, memory normalization/retrieval, security policy primitives, and voice utility logic.
- **Integration-level:** FastAPI `TestClient` against temporary file-backed SQLite databases with providers stubbed; auth, conversation, memory, tools, approvals, Emergency Stop, and recovery paths are covered.
- **Persistence/recovery:** SQLite migrations, memory persistence across engine restart, Emergency Stop persistence across engine restart, conversation persistence, startup initialization, and atomic security counters are covered.
- **Desktop:** Vitest covers API request behavior and voice helper behavior. TypeScript and production build checks run separately.
- **Coverage measurement:** No coverage plugin or dependency was added. The suite reports test counts; line and branch coverage percentages were not measured.

## Actual verification results

- Backend full suite: `python -m pytest -q -p no:cacheprovider --basetemp=.pytest_p14_full` — **55 passed**.
- Desktop tests: `npm.cmd test -- --run` — **14 passed** in 2 test files.
- TypeScript: `npx.cmd tsc --noEmit` — passed.
- Production frontend build: `npm.cmd run build` — passed; Vite 6.4.6 transformed 1,588 modules.
- Focused backend reliability tests — **27 passed** before the final full run.
- Live local Ollama health probe — available; models reported: `qwen2.5-coder:latest`, `qwen2.5-coder:7b`.
- Live local generation smoke test — passed with `qwen2.5-coder:7b`; the harmless exact-response prompt returned `ORBIT_LOCAL_SMOKE_OK` in **39,923 ms**. This confirms basic inference only; it is not a performance or language-quality benchmark.
- Cloud provider live calls were not made. No credential was used outside hermetic redaction tests.
- Desktop tests/build required the authorized outside-sandbox route because esbuild/Vite could not traverse the workspace parent path inside the sandbox. TypeScript passed inside the sandbox.

## Known limitations and unresolved risks

- The one local generation response took about 40 seconds. That is a substantial latency for interactive use on this machine; no multi-prompt, cold-start, thermal, memory, or concurrent inference benchmark was run.
- Cloud provider health means configuration is present, not that the API key, network, quota, or model endpoint works. A live cloud verification was intentionally not run.
- Desktop tests are service/helper tests, not browser/WebView E2E. No DOM test dependency is installed. Tauri native startup/shutdown remains unavailable under the current Windows Code Integrity restriction.
- Physical microphone behavior, local ASR, wake-word detection, recognition quality, and speech cancellation timing remain unresolved under P1.1. They were not represented as verified by P1.4.
- P1.2 text prompting is regression-tested, but multilingual model response quality was not measured by the single English Ollama smoke request.
- P1.3 semantic retrieval quality remains unmeasured; current retrieval is lexical by design.
- SQLite restart and concurrent security-counter tests pass, but power-loss, disk-full, database corruption, multi-process write contention, and high-load API testing were not performed.
- Client abort stops waiting in the desktop. It cannot guarantee that backend/provider work already in progress stops, so a cancelled request can continue consuming inference resources.
- There is no global inference concurrency limit, retry circuit breaker, or sustained leak/performance profiler. The current app should not be described as validated for unattended, high-concurrency, or production voice workloads.

## Production-readiness assessment

**Not production-ready for a general or always-on assistant deployment.** The automated regression foundation is healthy for the covered paths, the private routing and provider error leakage findings are fixed, and a local Ollama request succeeded. Release readiness remains limited by the long observed single-request latency, absent browser/native E2E and soak testing, blocked native Tauri build, unverified speech runtime, and lack of live cloud and multilingual quality measurements. P1.1 remains paused/incomplete with its outstanding requirements intact. P1.2 and P1.3 remain implemented within their documented limits.

P1.4 is complete. Stop here; do not begin P2 without approval.
