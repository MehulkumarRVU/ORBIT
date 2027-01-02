# ORBIT — Project Status

**Current Sprint:** Sprint 2 — Integration, Safety & Real-World Validation

**Current status (2026-12-31):** P2.2.4.5 Durable Execution Foundation and its P2.2.4.5.1/5.2 verification records are pushed to `origin/main`. P2.2.4.5.2 closed the two independent-review test gaps; the final automated reliability recommendation is **APPROVE** for the documented single-process SQLite scope. This does not certify production readiness. Separately, native Windows/Tauri build validation remains blocked pending an approved Code Integrity route, and local wake-word/ASR plus packaged WebView2 capture acceptance remain outstanding. Historical repository-provenance notes below predate the canonical GitHub remote being established and are superseded for current Git state by the latest verification record at the end of this document.

## Completed Milestones

- [x] Hardware & environment audit (`docs/development/environment.md`)
- [x] Repository structure & docs (`PRD.md`, `TECH.md`, `IMPLEMENTATION.md`, `AGENTS.md`, `README.md`, `.gitignore`, `.env.example`, ADR 0001)
- [x] FastAPI backend core & SQLite database (`backend/app/main.py`, `backend/app/core/*`, `backend/app/models/entities.py`, `backend/app/schemas/schemas.py`)
- [x] Hybrid AI router (Ollama local-first + optional Gemini / OpenAI-compatible cloud adapter), persistent memory vault CRUD, allowlisted Windows tool registry & audit log
- [x] Agent orchestrator with basic approval gates + Email Assistant, Freelance CRM / Proposal / ₹ Income Tracker, Social Studio, Video Studio (script + SRT + local FFmpeg MP4 render), and Android Pairing APIs
- [x] Tauri 2 + React + TypeScript + Tailwind CSS desktop command center (`apps/desktop`) with JARVIS-inspired HUD, animated voice orb, and multilingual EN/HI/Hinglish voice controls
- [x] Android companion Expo scaffold (`apps/android`) & shared API contracts (`packages/shared-contracts`)
- [x] Automated test suite & Vite production build verified
- [x] **Sprint 2 Implementation Audit** (`docs/development/SPRINT_2_AUDIT.md`) — live Ollama probed online, security gaps & missing master-spec modules documented
- [x] **Sprint 2 Task 1 — Emergency Stop, Policy Engine & Server-Side Approvals** — persistent global stop, centralized authorization, exact action/resource/payload approvals, atomic single-use approval/quota checks, and append-only audit logs
- [x] **Sprint 2 Task 2 — Security Hardening** — removed shell launchers, safely opens Windows Settings, uses FFmpeg UTF-8 text files with expansion disabled, stores/verifies full pairing-token hashes, enforces configured `ORBIT_API_TOKEN`, and limits default file roots to the ORBIT workspace
- [x] **Sprint 2 Task 4 — Desktop Safety UI and Integration Fixes** — configurable API base, in-memory Bearer authentication, backend-driven Emergency Stop and explicit resume, exact server-side approval UI, surfaced connection/auth errors, CommandView hook-order fix, and remediated frontend dependency advisories
- [x] **Audit Log Viewer** — added a desktop view for the latest 50 append-only tool/policy events; tool catalog and audit-history endpoints are owner-authenticated when an API token is configured.
- [x] **P0 Security Boundary Review** (`docs/audits/P0_SECURITY_REVIEW.md`) — verified tool and agent authorization, approval binding, owner authentication, append-only audit controls, Emergency Stop, atomic daily limits, and shell-free Windows allowlisting; closed credential retention in audit and approval records.
- [x] Preserved all 12 pre-existing SQLite tables; added only `system_control_state`, `approval_requests`, and `daily_policy_limits`

## Sprint 2 — Milestone Status

- [x] Task 1: Emergency Stop (`"ORBIT, stop all operations."`) + Green/Yellow/Red Policy Engine + server-side `ApprovalRequest` lifecycle
- [x] Task 2: Security hardening (FFmpeg textfile rendering, shell-free launcher allowlist, workspace-only default paths, pairing token hash/verify, API token enforcement)
- [x] Task 3: Live integration verification — Ollama EN/HI/Hinglish, SQLite restart persistence, security flows, pairing, audit-log immutability, and real FFmpeg title rendering verified
- [x] Task 4: Desktop safety UI (Emergency Stop control, `VITE_ORBIT_API_BASE`, `CommandView` hook cleanup, `npm audit`)
- [ ] Task 5: Tauri 2 native build readiness — Tauri config and Windows icons are present; native build and launch remain blocked by the Rust MSRV mismatch and Tauri CLI policy restriction.
- [x] Task 5A: Read-only diagnosis of Rust, Windows Code Integrity, Git tracking state, and native build prerequisites; remediation is pending approval.
- [ ] Task 5B: Side-by-side Rust 1.101.0 installed, but compiler execution is blocked by Code Integrity; Cargo validation/build stopped before running.

## Verification Results

- **Backend (`pytest -q`):** `24 passed` in `10.86s`; existing deprecation notices remain for the unset `pytest-asyncio` fixture-loop scope and Starlette's `httpx` TestClient integration.
- **P0 verification:** Full backend suite `27 passed`; selected security/API regressions `27 passed`; desktop suite `6 passed`; standalone `npx tsc --noEmit` passed; production `npm run build` passed (TypeScript + Vite 6.4.6, 1,587 modules). Vite/esbuild required an authorized run outside the filesystem sandbox because config loading otherwise failed on parent-directory access. Native Tauri validation remains blocked by the separately documented Windows Code Integrity restriction.
- **Sprint 2 Task 3 — Ollama:** Live requests to local `qwen2.5-coder:7b` returned English, Hinglish, and Hindi responses from `ollama` with `fallback_used=false`. Hindi response was inspected as Unicode (45 Devanagari codepoints), avoiding console-encoding ambiguity.
- **Sprint 2 Task 3 — FFmpeg repair:** Implicit font discovery in the Windows FFmpeg build crashed with `3221225477` (`0xC0000005`) while Fontconfig reported its default config missing. The renderer now copies the locally installed `%WINDIR%\Fonts\Nirmala.ttc` into its temporary render directory and passes that relative `fontfile` to both `drawtext` filters; UTF-8 `textfile` input and `expansion=none` are preserved. Normal and special-character renders produced 5-second H.264 MP4s (1280x720; 12,349 and 15,935 bytes). `ffprobe`, full decode, and frame extraction all returned exit code 0. Extracted frames visibly showed the normal title and the literal special title `Orbit %{1+1};drawtext=text=INJECTED: 'नमस्ते' café`.
- If title rendering fails but a canvas fallback can be generated, the project now remains `failed` and the log explicitly says that only a blank canvas was produced; missing local font files also fail explicitly.
- **Sprint 2 Task 3 — SQLite:** A memory record and an existing conversation both remained readable after stopping and restarting the backend against the same isolated file-backed SQLite database. Emergency Stop also remained active across that restart.
- **Sprint 2 Task 3 — Security:** With `ORBIT_API_TOKEN` configured, missing-token access returned `401` and valid-token access returned `200`. Emergency Stop blocked chat (`403`) and persisted across restart; unauthenticated resume returned `401`, unconfirmed resume returned `400`, and authenticated explicit resume returned `200`. An unapproved delete and an approval used against a different resource returned `403`; the approved exact-resource delete returned `200`.
- **Sprint 2 Task 3 — Pairing and audit:** Valid pairing verification returned `200`, invalid pairing returned `401`, and device listings did not expose raw access tokens. ORM update and delete attempts against `tool_executions` were both rejected by SQLite triggers, with the audit-row count unchanged.
- **Sprint 2 Task 4 — Desktop tests/build:** `npm test` passed (`6 passed`); `npm run build` passed (`tsc` plus Vite production build, Vite 6.4.6).
- **Sprint 2 Task 4 — Live desktop integration:** Ran the Vite desktop against an isolated backend configured through `VITE_ORBIT_API_BASE`. The HUD showed the backend's active state; clicking Emergency Stop changed it to stopped, and a sensitive `launch_app` request was blocked with `execution_status=blocked` and `approval_status=stopped`. Resume stayed disabled until the explicit confirmation checkbox was selected, then the backend returned to active. Stopping the isolated backend also produced the offline banner and a clear security-state-unavailable message.
- **Sprint 2 Task 4 — Approval UI:** Created a `launch_app` approval request in the isolated database and verified the UI showed its exact request ID, action, `tool:launch_app` resource, action hash, and payload (`{"app_name":"notepad"}`). Denied the test request; did not approve or execute it, so no application was launched.
- **Sprint 2 Task 4 — API authentication:** Frontend tests verified Bearer header injection, token removal from subsequent requests after clearing in-memory state, and surfaced HTTP 401 errors. The backend regression test `test_non_lockout_and_optional_token_auth` verifies loopback access when no token is configured, rejects missing/wrong tokens with 401 when configured, accepts valid Bearer and `X-Orbit-Token` headers, and keeps health access exempt. No actual credential was entered into the desktop or written to source.
- **Sprint 2 Task 4 — Dependency security investigation (2026-12-29, pre-remediation):** `npm audit` exited `1`; npm reported 6 vulnerable package records (3 moderate, 3 critical) spanning 15 unique GHSA IDs. `npm audit --omit=dev` reported 0 vulnerabilities. Every affected lockfile entry was marked `dev: true`, so the findings affected test/build/development tooling rather than shipped runtime dependencies. The Vite/esbuild issues could still expose developer machines or CI while the dev server/tests run; ORBIT's Vite config binds to `127.0.0.1` by default, reducing LAN exposure but not patching vulnerable code. The npm severity totals aggregate vulnerable package records; the Vite aggregate included one high and one low advisory in addition to its critical advisory.

  | Vulnerable package(s) and lockfile path(s) | Audit severity | Advisory IDs and affected ranges | `npm audit` fix availability |
  |---|---|---|---|
  | `vitest@2.1.9` (`node_modules/vitest`) | Critical | GHSA-5xrq-8626-4rwp: `<3.2.6` (Vitest UI server arbitrary file read/execute); it also inherits the mocker, tinypool, Vite, and vite-node findings below. | Common npm fix: `vitest@5.1.2`; major upgrade. |
  | `@vitest/mocker@2.1.9` (`node_modules/vitest/node_modules/@vitest/mocker`) | Moderate | GHSA-82fw-gwwq-j7x9: `>=2.1.0 <4.1.11`; GHSA-qxg6-89mg-rqv8: `>=2.1.0-beta.7 <4.1.12`. | `@vitest/mocker@4.1.12` is the common patched version. |
  | `tinypool@1.1.1` (`node_modules/tinypool`) | Critical | GHSA-5gmw-xhrv-c9v3: `<=2.1.0`; GHSA-85c8-ppgw-ccpr: `<2.1.2` (worker-option prototype-pollution/RCE findings). | `tinypool@2.1.2` clears both ranges; npm's common fix is Vitest 5.1.2. |
  | `vite@5.4.21` (`node_modules/vite-node/node_modules/vite`, `node_modules/vitest/node_modules/vite`) | Critical aggregate | GHSA-4w7w-66w2-5vf9 `<=6.4.1`; GHSA-v6wh-96g9-6wx3 and GHSA-fx2h-pf6j-xcff `<=6.4.2`; GHSA-698v-4r3x-3vcv, GHSA-r825-w8mm-5pxw, GHSA-587h-7wmj-h5pm, GHSA-9jrq-w75r-8gcw, and GHSA-rq7h-c2jc-7f22 `<=6.4.3`; GHSA-p4f5-76q4-ffq7 `>=4.0.0 <6.4.6` (network-exposed dev-server RCE). The individual advisories include moderate, high, and low severities. | Vite `6.4.6` clears the reported Vite 6 ranges; npm's graph-wide fix is Vitest 5.1.2. |
  | `esbuild@0.21.5` (`node_modules/vite-node/node_modules/esbuild`, `node_modules/vitest/node_modules/esbuild`) | Moderate | GHSA-67mh-4wv8-2f99: `<=0.24.2` (cross-origin requests can read dev-server responses). | `esbuild@0.25.0` or later; current top-level `esbuild@0.25.12` is already fixed. |
  | `vite-node@2.1.9` (`node_modules/vite-node`) | Moderate | npm reports affected range `<=2.2.0-beta.2` through its vulnerable Vite dependency; no separate GHSA is attached to this package record. | Removed from Vitest 4's dependency graph; npm's graph-wide fix is Vitest 5.1.2. |

  The pre-remediation lockfile's top-level `vite@6.4.6` and `esbuild@0.25.12` were fixed; vulnerable copies were nested under Vitest 2's old Vite 5 / vite-node stack. Registry metadata confirmed `vitest@4.1.12` depends on `@vitest/mocker@4.1.12`, accepts Vite `^6.0.0 || ^7.0.0 || ^8.0.0`, and no longer depends on vite-node or tinypool.

  **Approved remediation applied:** `vite` is now `^6.4.6` and `vitest` is now `^4.1.12`; `package-lock.json` was regenerated through npm. The resolved tree has `@vitest/mocker@4.1.12`, Vite `6.4.6`, and esbuild `0.25.12`; vulnerable `vite-node` and `tinypool` are absent. `npm audit` and `npm audit --omit=dev` both report 0 vulnerabilities. No `--force` flag or new direct dependency was used.

  This was a Vitest major-version migration (2 to 4). Vitest 4 requires Node >=20 and Vite >=6; the inspected host is Node 24.12.0 and meets that requirement. The npm-forced Vitest 5.1.2 recommendation is also a breaking major upgrade and requires Node >=22.12 plus Vite >=6.4.0, so Vitest 4.1.12 was the less disruptive common fix. Expected migration risks included mock/spy behavior, test discovery/excludes, coverage defaults/options, custom runner/config use, and build/test scripts. The current desktop has one small Vitest file, no coverage configuration, and `vitest run`; no application code changes were needed.
- **Frontend after dependency remediation:** `npm test` passed (`6 passed`) on Vitest 4.1.12; `npm run build` passed on Vite 6.4.6.
- **Backend regression suite after dependency remediation:** `24 passed` in `18.78s`; the existing `pytest-asyncio` fixture-loop and Starlette TestClient deprecation warnings remain.
- **Sprint 2 Task 5 — Tauri config and icons:** `tauri.conf.json` parses as JSON; identifier `com.orbit.personal-ai`, product `ORBIT`, 1360×860 resizable window, dev URL `http://127.0.0.1:1420`, frontend output `../dist`, and active bundling were verified. All configured icon paths exist. PNG dimensions are 32×32, 128×128, 256×256, and 512×512; the ICO contains 16×16, 24×24, 32×32, 48×48, 64×64, and 256×256 images and loads through Windows GDI+. Icons use the existing ORBIT orb color/ring motif. The default capability remains limited to `core:default`; no Tauri plugins were added.
- **Sprint 2 Task 5 — Rust and Windows prerequisites:** `cargo metadata --no-deps --format-version 1` parsed the manifest. `cargo check` and `cargo build --release` both stop before compiling ORBIT source: installed `rustc 1.93.0` is below `cargo-platform@0.3.5`'s required Rust `1.97`. The `x86_64-pc-windows-msvc` target, Visual Studio 2022 Build Tools (MSVC 14.44.35207; `cl.exe` and `link.exe` available after `vcvars64.bat`), and WebView2 Runtime 159.0.4402.78 are installed. Windows Application Control blocked the Tauri CLI native Node binding, so its CLI/schema validation and bundling could not run. No `target/release/orbit-desktop.exe` or native installer bundle was generated. The generated `Cargo.lock` records the dependency resolution that exposed this MSRV requirement.
- **Sprint 2 Task 5 — Live desktop/backend integration:** With an isolated file-backed SQLite database and no configured API token, FastAPI health returned `healthy`, the HUD reported the backend online and `local_loopback`, and the backend reported Emergency Stop active after the HUD control was clicked. A `launch_app` request carrying client-supplied `approved: true` was blocked with `execution_status=blocked` and `approval_status=stopped`. Resume stayed disabled until the explicit confirmation checkbox was selected, then backend and HUD returned to active. The Agents & Tools UI displayed a server-created pending approval's exact ID, action, resource, hash, and payload; the test request was denied and not executed. The configured-token desktop entry flow was not run live; Bearer-token behavior and configured-token rejection/acceptance remain covered by frontend and backend regression tests.
- **Sprint 2 Task 5 — Final verification:** `npm test` passed (`6 passed`); `npm run build` passed (`tsc` plus Vite 6.4.6 production build); `python -m pytest -q` passed (`24 passed`); `npm audit` reported `0 vulnerabilities`; and `git diff --check` passed. The frontend production output is `apps/desktop/dist/`; it is not a native desktop executable or installer.

## Security Notes

- Server-side approvals are single-use, expire, and are checked against exact action, resource, and canonical payload. Client-supplied `approved: true` and direct agent-task approval cannot bypass them.
- Daily Yellow Zone policies use a conditional database increment and are tested under concurrent requests.
- Emergency Stop survives backend restart, cancels queued work/approvals, blocks new authorized work, and requires owner authentication plus `confirm_resume=true` to resume.
- SQLite triggers prevent updating or deleting `tool_executions`.
- No dependencies were added. Task 4 added a masked token-entry field backed only by in-memory state; the token is not stored in localStorage/sessionStorage or embedded in Vite configuration. Server-side `SecurityAuthority` remains authoritative for stop, approvals, and sensitive execution.
- Task 4 e2e integration used an isolated temporary SQLite database and loopback backend. The test approval was denied, the backend and Vite processes were stopped, and the temporary database plus SQLite sidecars were removed. The real API-token entry flow was not exercised end-to-end with a live token; bearer handling and token-required behavior were covered by frontend and backend automated tests.
- Pairing returns the raw token only once at device creation; existing paired-device rows migrate additively with a null token hash and cannot authenticate until re-paired.
- When `ORBIT_API_TOKEN` is configured, API routes require a Bearer or `X-Orbit-Token` header except health and pairing-token verification. Without it, existing loopback-only owner access is retained.
- Task 3 verification used an isolated temporary database and a generated temporary API token; no production database or credentials were used. The temporary server and files were removed after verification.
- **Remaining renderer limitation:** Windows installations without `%WINDIR%\Fonts\Nirmala.ttc` will report a failed render rather than use implicit font discovery or claim that a blank canvas contains the title.

## Environment Notes

- Python `3.13.14` in `backend/.venv` (Python 3.12 not installed on host).
- Ollama `0.40.26` pre-installed with `qwen2.5-coder:7b` (auto-detected).
- FFmpeg `9.1` available locally for MP4 video rendering.

## Sprint 2 Task 5A — Native Build Environment Repair (investigation only)

### Rust toolchain

- Installed `rustc` and Cargo are both `1.93.0`; active/default toolchain is `stable-x86_64-pc-windows-msvc`, with `x86_64-pc-windows-msvc` installed.
- `rustup check` reports stable `1.101.0` available (official release dated 2026-12-22); rustup itself is `1.28.2`, with `1.29.4` available.
- The locked dependency declares `cargo-platform 0.3.5` with `rust-version = "1.97"`. `cargo tree -i cargo-platform --locked` traces it through `cargo_metadata 0.23.1` and `tauri-utils 2.11.1` to `tauri-build 2.8.1` and `tauri 2.13.1`. This confirms the build failure is an MSRV mismatch, not a Rust source diagnostic.
- Recommended, not applied: install `1.101.0-x86_64-pc-windows-msvc` side-by-side and run Cargo with that explicit toolchain. This meets the dependency MSRV without downgrading dependencies or changing the existing default toolchain. The official release is documented at https://blog.rust-lang.org/2026/12/24/Rust-1.101.0/.

### Windows Application Control

- Code Integrity Operational events `3033` and `3077` at `2026-12-29 23:56:12 +05:30` identify `node.exe` loading `apps/desktop/node_modules/@tauri-apps/cli-win32-x64-msvc/cli.win32-x64-msvc.node`.
- Event `3077` reports policy `VerifiedAndReputableDesktop`, requested signing level `2`, validated signing level `1`, and status `0xC0E90002`. Event `3033` reports that the module did not meet Enterprise signing-level requirements. `Get-AuthenticodeSignature` reports `NotSigned`; the module SHA-256 is `770466E4FA4DB9B5054C6F828B14198DE18469C2E963213F7364BDF7C6B1B33F`.
- This is a Code Integrity policy/signing-trust rejection. It is not evidence of an incompatible Node ABI: Node is `v24.12.0` on `win32-x64`; both Tauri CLI packages are `2.13.1`, and the platform package targets Windows x64 with `engines.node >= 10`. The native binding could not be loaded, so runtime ABI compatibility remains unverified. No matching AppLocker events were found.
- Recommended, not applied: ask the endpoint-security administrator to review this exact upstream package and choose an approved signed distribution or a formally managed policy decision. Alternatively, use an organization-approved build host. Do not disable or locally bypass Code Integrity/Application Control.

### Git repository state

- Repository root is `C:/Users/kumar/OneDrive/Desktop/Orbit`, branch `master`. `git status --short` lists project files as untracked; `git ls-files` reports zero tracked paths, `.git/index` is absent, `git show-ref` has no refs, `git log` reports no commits, and `.git/config` has no remote.
- `.git` was created at `2026-12-29 15:55:28 UTC`, about 20 seconds before `README.md` and `.gitignore`. `IMPLEMENTATION.md` explicitly lists `git init` in the initial repository/environment audit milestone. This evidence favors a newly initialized repository over lost pre-existing metadata, but cannot prove the history of the workspace before that timestamp.
- The object database contains 226 loose dangling blobs (about 1.94 MB), but no trees, commits, tags, refs, or reflogs. A read-only hash comparison found matching blobs for 98 of 99 scanned non-generated current source/config files. These blobs preserve some file contents but do not recover a base revision, branch history, or canonical remote.
- `.gitignore` is present and not ignored. Its rules correctly ignore generated `node_modules`, `dist`, `backend/.venv`, and `.env` paths; it does not ignore source files. The empty index/history—not `.gitignore`—explains the untracked status.
- Recommended, not applied: confirm the canonical remote and intended base revision with the owner, then compare that history through a non-destructive, approved procedure. No files were staged, committed, reset, cleaned, or deleted.

### Other native build prerequisites and remediation plan

- Visual Studio 2022 Build Tools (MSVC 14.44.35207), `cl.exe`, `link.exe`, Windows SDK 10.0.26100.0 resource tools, the `x86_64-pc-windows-msvc` Rust target, and WebView2 Runtime 159.0.4402.78 are present.
- No `candle.exe`, `light.exe`, `makensis.exe`, or `wix.exe` was found on PATH. Tauri documents MSI bundling with WiX Toolset v3 and setup-executable bundling with NSIS (https://v2.tauri.app/distribute/windows-installer/); those installer-specific tools would need an approved installation if that bundle type is selected. They are not required merely to emit a Cargo release executable.
- Tauri CLI `2.13.1`, its Windows x64 native package `2.13.1`, and Rust Tauri crate major version 2 are aligned. Configuration checks remain blocked by the native binding policy denial.
- After approval: obtain the approved Code Integrity route for the Rust compiler DLL and Tauri CLI binding; use the side-by-side toolchain; select an installer format and approve its required tool; confirm repository provenance; then rerun Cargo check and the chosen native build. No application, dependency, Cargo.lock, Windows policy, or Git changes were made during Task 5A investigation.

## Sprint 2 Task 5B — Side-by-Side Rust Toolchain Validation

- Ran `rustup toolchain install 1.101.0-x86_64-pc-windows-msvc --profile minimal`. Rustup reported Rust `1.101.0 (4fe83d837 2026-12-22)` and installed `cargo`, `rust-std`, and `rustc`; the install output also reported `(timeout reading rustc version)`.
- During the installation command, rustup performed its built-in self-update: rustup changed from `1.28.2` to `1.29.4`. The stable default was not changed: `rustup show active-toolchain` remains `stable-x86_64-pc-windows-msvc (default)`, with default `rustc 1.93.0` and Cargo `1.93.0`.
- Side-by-side Cargo runs and reports `cargo 1.101.0 (6b5fa4792 2026-12-16)`. Invoking `rustc +1.101.0-x86_64-pc-windows-msvc --version --verbose` and `rustup run 1.101.0-x86_64-pc-windows-msvc rustc --version` both returned exit code `-1058471934` (`0xC0E90002`) with no compiler output.
- Code Integrity Operational events `3033` and `3077` at `2026-12-30 00:22:47–00:22:51 +05:30` identify `rustc.exe` attempting to load `%USERPROFILE%/.rustup/toolchains/1.101.0-x86_64-pc-windows-msvc/bin/rustc_driver-b695d68a1764dd57.dll`. Policy `VerifiedAndReputableDesktop` required signing level `2`; validated level was `1`; status was `0xC0E90002`. The DLL's event SHA-256 flat hash is `4B5DDEA319E46378A0964182E091FB8FB72F68F46C108661BC6FCC6850587605`. This is the enterprise Code Integrity restriction, not a Rust compile error.
- Per the stop condition, neither `cargo check` nor `cargo build --release` was run. No Cargo compiler warnings or source errors were produced because `rustc` was blocked before startup. `Cargo.lock` remained unchanged (SHA-256 `40D3347D4006FA8522BE6BEA1E57B9D614542981E7921E972B0051539E13AA5F`). No Tauri CLI command or policy bypass was attempted.
- Next action requires endpoint-security administrator approval for a compliant Rust toolchain/signing route. Once approved, validate Rust 1.101.0 and run Cargo checks/build; do not retry before policy resolution.

## Sprint 2 Task 5 — Independent Frontend and Backend Validation

- The React frontend was served by Vite at `http://127.0.0.1:1420/` and connected to an isolated FastAPI backend at `http://127.0.0.1:8000/`. Backend health returned `healthy`; the browser HUD displayed `CORE API ONLINE`, `OPERATIONS ACTIVE`, and `local_loopback`. Backend logs confirmed successful health and security-status requests from the frontend. The test used the existing loopback authentication behavior with `ORBIT_API_TOKEN` unset; no credential was entered or logged.
- Configured API-token regression: `tests/test_security_authority.py -k token` passed (`1 passed, 7 deselected`). Frontend tests also passed (`6 passed`), covering the existing Bearer-token client behavior.
- Frontend production build passed (`tsc` plus Vite 6.4.6); `npm audit` found `0 vulnerabilities`. Complete backend suite passed (`24 passed`); existing pytest-asyncio fixture-loop and Starlette TestClient deprecation warnings remain.
- No Emergency Stop or Resume action was invoked in this browser check. Existing SecurityAuthority and Emergency Stop regression coverage remains unchanged. Temporary services and the isolated database were stopped/removed after verification.
- Remaining Sprint 2 items that do not require native compilation: Git provenance still needs the owner to identify the canonical remote/base history before repository tracking can be repaired; existing test deprecation warnings and the documented missing-`Nirmala.ttc` renderer limitation are non-native maintenance items. No new application defect was found in the frontend/backend validation. Native Tauri schema/installer and Windows executable validation remain blocked until IT provides an approved Code Integrity route.

## Sprint 2 Final Follow-up — Git Repository Provenance Investigation

- Local `.git/config`, README, PRD, TECH, IMPLEMENTATION, AGENTS, project status, and VS Code workspace settings contain no canonical ORBIT GitHub URL. `IMPLEMENTATION.md` describes `git init`; `.git/HEAD` points to unborn `master`, matching the configured `init.defaultBranch=master`, but this does not establish a remote default branch.
- An unauthenticated public GitHub API query returned 14 public repositories for the account associated with this workspace; none matched ORBIT or the project description. An exact public repository search for `ORBIT Personal AI Operating System` returned zero matches. `gh auth status` reports that no GitHub account is logged in, so private repositories are not visible. Public same-name search results were unrelated projects and were not treated as canonical candidates.
- No canonical remote, intended remote default branch, or base revision is recoverable from the available local metadata or public search. Therefore a local-versus-canonical-remote structure comparison could not be performed; conflicts and missing files cannot be determined. No remote API candidate was used to overwrite or alter local files.
- Safe recovery recommendation: preserve this workspace and its loose Git objects. Ask the owner to supply/confirm the canonical GitHub URL and intended branch or revision, with authorized access if private. After separate approval, compare against a separate read-only clone or remote tree first, then plan any tracking repair without replacing this workspace. Do not initialize, add a remote, fetch, reset, stage, or prune the existing repository as part of this investigation.

## Current Workstream Status

### P1.1 — Voice Foundation (implementation paused at local-runtime boundary)

The owner authorized P1.1 and confirmed that no IT-approved native runtime route is available. Dependency-free improvements to the existing desktop speech path are implemented; local speech recognition and wake-word detection are **not complete**. P1.2 is independently authorized and documented below.

- Added typed speech helpers for locale selection, final-result extraction, and actionable recognition failure messages.
- Hardened the push-to-talk lifecycle: recognition instances are single-owner; stale callbacks are ignored; microphone start failures and browser permission/device/network errors are surfaced; starting the microphone cancels current TTS; cancelled/unmounted sessions close or stop capture.
- Hardened speech output against stale `onend`/`onerror` callbacks after interruption.
- Added `AbortSignal` support for chat requests and a desktop Cancel response control. Cancellation prevents the UI from treating an intentional abort as a backend outage; it cannot guarantee that already-started backend/provider computation stops immediately.
- Added a visible disclosure that browser speech recognition may process audio outside ORBIT. The AI chat continues to use the existing selected privacy mode; Private remains the initial mode.
- **Verification:** desktop tests `10 passed`; `npx tsc --noEmit` passed; production build passed (Vite 6.4.6, 1,588 modules). Vite/Vitest needed authorized execution outside the filesystem sandbox because sandboxed esbuild could not traverse to the workspace config.
- **Unresolved:** speech recognition remains browser-managed and is not guaranteed local or quality-verified; native WebView/browser microphone, installed voice inventory, English/Hindi accuracy, long-session behavior, and actual cancellation timing were not hardware-tested. Wake-word detection and local ASR remain paused until IT supplies an approved native runtime route. No Code Integrity policy was bypassed, and no model/dependency was installed.

Outstanding P1.1 requirements remain: approved local voice runtime; local ASR verification; wake-word detection; physical microphone testing; recognition quality testing; speech cancellation timing validation.

P1.1 remains paused/incomplete until its local wake/ASR runtime gate and remaining voice acceptance checks are resolved. P1.2 proceeds independently as authorized.

### P1.2 — Multilingual Intelligence

**Implementation status:** Text-language handling implemented and verified; actual model-language quality remains unverified. P1.1 is still paused independently.

- Added dependency-free language detection for English, Hindi with Devanagari Hindi markers, and heuristic Latin-script Hinglish. Explicit language selection overrides detection; unsupported/ambiguous auto input retains the conversation language or defaults to English.
- Added language-specific system prompt instructions and localized offline fallback text. Effective language is returned in `ChatResponse`, stored on each conversation, and used for TTS locale selection.
- Chat and memory text/tags are normalized to Unicode NFC at persistence boundaries; Unicode search and round-trip behavior are covered by tests. No schema migration or new dependency was needed.
- Additional Indian languages are documented as planned only. Bengali/Assamese, Punjabi, Gujarati, Odia, Tamil, Telugu, Kannada, Malayalam, and romanized variants have no implementation or quality claim.
- **Verification:** backend suite `36 passed`; desktop suite `12 passed`; standalone TypeScript check passed; production frontend build passed (Vite 6.4.6, 1,588 modules). Tests use a hermetic stub router; actual Ollama/cloud response adherence and speech recognition were not tested.

### P1.3 — Persistent Memory Intelligence

**Implementation status:** Implemented and verified within the limits documented in `docs/audits/P1_3_MEMORY_REVIEW.md`. P1.1 remains paused/incomplete; P1.2 remains implemented with model/speech quality limits unchanged. P1.4 has not started.

- Kept SQLite and added backward-compatible columns for stable memory keys, source conversation/message provenance, update timestamps, and persistent conversation privacy. Existing memory timestamps are backfilled; older conversations default to non-private because historical privacy cannot be reconstructed.
- Added validated memory categories, Unicode NFC normalization, explicit user-directed extraction, duplicate merging, keyed correction of common facts/preferences, credential rejection, and retrieval ranking by lexical relevance with importance only as a small tie-breaker.
- Private conversation status latches across turns and forces local routing. Extraction is skipped for private conversations; extracted memories are private by default and private entries are only eligible for local inference. Memory content is marked as untrusted context in the system prompt.
- **Verification:** backend suite `43 passed`; desktop suite `12 passed`; standalone TypeScript check passed; production frontend build passed (Vite 6.4.6, 1,588 modules). Tests cover memory persistence/restart, Unicode, duplicates/corrections, relevance, secret rejection, privacy, API authentication/ownership, conversation privacy routing, legacy SQLite migration, and regression compatibility.
- **Limitations:** lexical retrieval can miss paraphrases without overlapping terms; extraction and category/key detection are heuristic; no embedding model or semantic search is present. Legacy conversations cannot be retroactively classified private. No new dependency or external service was added.

P1.3 is complete. P1.4 was completed under separate authorization and is recorded below.

### P1.4 — Testing and Reliability

**Implementation status:** Complete and verified within the limits documented in `docs/audits/P1_4_RELIABILITY_REVIEW.md`. P0 controls and P1.3 privacy boundaries remain in force. P1.1 remains paused/incomplete; P1.2 and P1.3 remain preserved.

- Added hermetic AI routing/provider tests for Ollama-first behavior, local-to-cloud fallback, cloud-to-local fallback, private-route enforcement, unavailable provider reporting, empty model responses, local health failure, and credential-safe provider errors.
- Added FastAPI lifespan startup/shutdown and startup-failure tests, plus a private chat provider-failure integration case that asserts an explicitly local offline response and fallback metadata.
- Expanded desktop API reliability tests for disconnected backend recovery, interrupted response-body reads, and quiet cancellation. Existing voice helper tests cover recognition locale, final transcript filtering, failure mappings, TTS selection, and interruption states.
- Hardened the router so private requests always override a cloud preference to local. Hardened cloud-provider error messages so exception details cannot expose Gemini query-string keys or configured URL credentials. Local-only offline responses no longer suggest cloud configuration as a remedy.
- **Verification:** backend suite `55 passed`; desktop suite `14 passed`; TypeScript check passed; production build passed (Vite 6.4.6, 1,588 modules). Live local Ollama health and generation smoke checks passed; generation took about 40 seconds. No live cloud calls were made.
- **Limits:** No browser/WebView end-to-end or native Tauri lifecycle tests are configured. Physical audio, speech quality/cancellation timing, live cloud calls, and sustained resource benchmarks remain external/hardware checks. One local text-only Ollama smoke request passed; vision and multilingual model quality remain unverified.

P1.4 is complete after the final regression pass. Stop here pending approval; P2 has not begun.

### P2.1 — Screen Intelligence

#### P2.1 audit

The source-level architecture, threat model, and model inventory are recorded in the P2.1 audit, architecture, and security review documents. No OCR, image reasoning, vision model, provider route, or agent integration is implemented.

#### P2.1.1 — Capture Foundation

**Implementation status:** Secure one-shot capture foundation remains implemented independently. Packaged WebView2 and physical capture acceptance tests remain outstanding. P2.1.2 is closed as evaluation-only and local vision implementation is deferred; no vision provider has been implemented.

- Added an explicit Capture Screen control that calls the WebView display picker from the click path, reads one frame only, resizes to at most 1920×1080, sends one JPEG to the local backend, and stops tracks. The visible status and privacy disclosure say the backend validates and discards the image without analysis.
- Added authenticated `POST /api/v1/screen/capture` with a 2 MiB request limit, JPEG MIME/framing and dimension checks, SecurityAuthority authorization, Emergency Stop checks before and after input handling, and safe metadata-only auditing. The endpoint has no database image storage, memory integration, AI provider call, cloud route, or tool/agent connection.
- No Tauri plugin, native dependency, Python package, model, database schema, or Tauri capability was added. This keeps the current `core:default` capability and avoids an unverified native Code Integrity path.
- Cancellation aborts client transfer; active streams are stopped in cleanup paths. The operating system/WebView picker cannot be programmatically closed after it opens, so the UI asks the user to close the picker to complete cancellation. Memory clearing is best-effort and is not secure zeroization.
- **Verification:** results for backend, desktop, TypeScript, and production build are recorded in `docs/audits/P2_1_1_CAPTURE_IMPLEMENTATION.md`. Unit tests do not prove the real packaged WebView2 picker, OS consent surface, multi-monitor/DPI behavior, or physical capture.
- **Limitations:** Backend checks JPEG marker/scan framing and dimensions, but does not decode compressed pixel data. There is no OCR or visual understanding. The selected screen contents are sensitive; avoid capturing secrets. A screenshot cannot authorize or invoke desktop automation.

P2.1.1 remains implemented at the automated foundation level only. Its one-shot local-backend capture path is independent of P2.1.2 and remains in place; packaged WebView2/physical acceptance is still outstanding.

#### P2.1.2 — Local Vision Model Evaluation (evaluation only)

**Final status: CLOSED — EVALUATION ONLY; LOCAL VISION DEFERRED.** Moondream 1.8B and Qwen2.5-VL 3B were pulled with separate approval and evaluated locally. Neither model is approved for implementation on the current hardware.

- The exact tags `moondream:1.8b` and `qwen2.5vl:3b` pulled successfully, with reported local sizes 1.7 GB and 3.2 GB. Qwen digest is `fb90415cde1e`; no other candidate was pulled. Both evaluation models remain installed locally and were unloaded after their runs; neither was uninstalled.
- Moondream’s seven sequential requests used generated in-memory synthetic dashboard/dialog images and were sent directly to the Ollama loopback API. Qwen used the same image generation and first dashboard prompt; the request was canceled before a response, and the remaining six Qwen cases were not run because available memory fell below 0.4 GB.
- Cold first requests for two distinct images took **83.2 s** and **73.1 s** wall time. Ollama reported 6.57 s model load for the first request; both initial unique-image prompt evaluations took about 56–62 s. Repeated/warm wall times ranged from **3.8–15.7 s**. The outputs still varied and were not reliably useful.
- Available system RAM was 3.77 GB before benchmark requests, fell to a sampled low of 1.69 GB during them, and was 4.33 GB after explicit unload. `ollama ps` showed **100% CPU**, 1.3 GB loaded model size, context 2048, and 0 bytes of VRAM use. A `llama-server.exe` snapshot during inference showed 2.44 GB RSS / 2.64 GB private memory. `ollama stop moondream:1.8b` succeeded, `ollama ps` became empty, and the runner exited.
- All seven calls returned without a crash or timeout. Description quality was poor/inconsistent: some broad dashboard details were recognized, but values/units and dialog text were wrong or hallucinated; two follow-up answers contained only coordinate-like values instead of descriptions. This is not a reliable screen OCR/troubleshooting result.
- All inputs stayed on localhost. No screenshot files, cloud calls, conversation/memory writes, agent/tool execution, or automation occurred. No application code, schemas, or dependencies were changed; no Code Integrity setting was changed. The approved model remains installed locally but was unloaded after measurement.
- Qwen loaded on 100% CPU and its runner reached about 3.80 GB RSS / 4.42 GB private memory. Available RAM fell from 2.92 GB before inference to a 327 MB low. The first image request had not returned after about three minutes and was canceled. `ollama stop qwen2.5vl:3b` unloaded it; `ollama ps` became empty and available RAM later measured 4.06 GB. No Qwen output quality or repeated inference result is available.
- Moondream returned seven requests but had 73–83 s first unique-image wall times and inconsistent/hallucinated descriptions; warm calls took 3.8–15.7 s. Qwen yielded no result in the observed run window. Both ran 100% CPU with zero VRAM reported.
- **Recommendation:** do not implement a vision provider from these results. Moondream’s description reliability failed the basic screen test. Qwen did not complete one screenshot request while consuming nearly all available RAM. Qwen quality is unmeasured; catalog claims are not performance results.
- **Feasibility:** local Ollama accepted Qwen image input, so the image path is technically compatible. Practical readiness is not demonstrated. Keep implementation gated on a model that meets measured unique-image latency, memory headroom, and repeatable quality requirements. Any future path must remain local-only and separate from automatic cloud routing.
- Full timings, outputs, memory measurements, method, and limitations are recorded in `docs/audits/P2_1_2_LOCAL_VISION_EVALUATION.md`.

P2.1.2 is closed as evaluation-only. Local vision implementation is deferred because neither candidate met the current evidence bar: Moondream had excessive cold latency, memory pressure, and unreliable descriptions; Qwen did not return within about three minutes and available RAM fell to 327 MB. P2.1.1 secure one-shot capture remains implemented independently. Do not uninstall either model. P2.2.1 architecture audit is now complete; wait for approval before P2.2.2 implementation.

#### P2.2.1 — Durable Background Jobs & Agent Orchestration Architecture Audit

**Status:** Audit complete; read-only.

The source audit confirmed that `AgentTask` persists a plan, while `AgentOrchestrator.execute` runs all steps synchronously in the authenticated request. ORBIT has no durable worker/queue, atomic task claim, lease, startup recovery, retry policy, task-level idempotency, or user cancellation endpoint. Tool allowlisting, `SecurityAuthority`, exact approval validation, Emergency Stop, daily policy limits, owner authentication and append-only tool audit remain the existing action boundaries.

Recommended direction is a sequential, bounded SQLite-backed local worker with atomic claims, lease/recovery state, per-step outcomes and execution-time security checks. Redis/Celery is not justified by current single-owner/local hardware requirements. No application source, schema, dependency or security changes were made, and tests were inspected but not run for this audit. Details and implementation/test/migration gates are in [P2.2 audit](../audits/P2_2_BACKGROUND_JOBS_AUDIT.md), [architecture recommendation](../audits/P2_2_BACKGROUND_JOBS_ARCHITECTURE.md), and [security review](../audits/P2_2_BACKGROUND_JOBS_SECURITY_REVIEW.md).

#### P2.2.2 — Persistent Background Job Engine

**Status:** P2.2.2.4 final independent verification was completed, and the user conditionally approved the documented single-process SQLite deployment to proceed to P2.2.3.

Added a SQLite-backed `BackgroundJob` and append-only lifecycle event table, authenticated API, idempotency, atomic claims and queue admission, monotonic job fencing generations, per-dispatch lease checks, and a shared AgentTask reservation for sync/background execution. Agent approvals bind owner, task, step and exact action/resource/payload. Worker sessions close before handlers; polling/heartbeat errors are supervised with bounded backoff and health status. Emergency Stop fences queued/running/retry-wait jobs; existing SecurityAuthority, tool allowlists and daily limits remain active. Agent execution is not auto-retried after uncertain outcomes.

P2.2.2.2 traced the reservation failure to SQLite `DATETIME` deserialization dropping timezone information while SQLAlchemy’s ORM update evaluator compared that naive value with aware UTC. P2.2.2.3 adds a type adapter that binds UTC consistently and restores UTC awareness on result load, preserving the existing database column representation. A real background execution test also exposed that the worker’s post-handler job fence called a task reservation callback after the orchestrator released that reservation; the orchestrator now detaches the task callback after the final task step, before release. Per-step and per-dispatch reservation checks remain in place.

P2.2.2.4 final verification reported backend **98 passed**; desktop **18 passed across 3 files**; TypeScript and production build passed; `git diff --check` passed. Its disposable-database probes verified UTC storage/load, real API synchronous execution, one-step and two-step background execution, stale lease and generation rejection, cross-path task reservation, and Emergency Stop during an active handler. The initial recovery limit of 100 rows per invocation is addressed by P2.2.3 iterative batches.

#### P2.2.3 — Recovery, Cancellation & Reliability Hardening

**Status:** P2.2.3.2 remediations were independently verified in P2.2.3.3. Approval is recommended for the documented single-process SQLite deployment, subject to the residual limitations recorded below. P2.2.4 has not started and remains unauthorized.

P2.2.3 adds repeated bounded expired-lease recovery, persisted owner-scoped cancellation, cooperative execution cancellation checks, execution deadlines, and safe recovery health fields. The additive SQLite migration adds `background_jobs.cancellation_requested_at`. A request to cancel queued/retry-wait work immediately records the terminal cancelled state; a running job records a cancellation request and stops at its next cooperative fence. Shutdown requests cooperative cancellation after the configured wait period. These paths cannot undo an external operation already dispatched or forcibly stop an arbitrary synchronous handler.

P2.2.3.2 adds periodic recovery sweeps and schedules recovery after claimed-job exceptions; background task reservations now use and are capped by the job's confirmed lease expiry. Recovery marks an abandoned task failed and clears its reservation only after token, generation and expiry predicates still match, and never resets it for automatic replay. A dedicated regression injects a real finalization write failure and waits for the running worker to recover the expired job without restart. Additional tests cover a 10-second job lease, reservation expiry during execution, both leases expiring after a worker crash, stale release, and reserving a fresh task after reconciliation. Durable human approval waiting remains explicitly out of scope; a queued task awaiting approval can be cancelled, but the worker does not park a running job for a human decision.

Independent P2.2.3.3 verification reran the backend (**116 passed**) and desktop (**18 passed across 3 files**) suites. Disposable probes recovered 250, 500 and 1,000 expired jobs in 3, 5 and 10 batches; two injected recovery query failures were followed by same-worker recovery without restart. A lease-boundary race can briefly leave a renewed job row paired with an expired task reservation that recovery fails closed; the dispatch fence blocks execution and the worker finalizes the job under token/generation checks. This is not atomic two-row renewal. Uncooperative handlers can outlive shutdown drain timeout, already-started external operations cannot be revoked, SQLite operation is single-process, and durable human approval waiting is absent. See [P2.2.3.3 independent verification](../audits/P2_2_3_3_INDEPENDENT_VERIFICATION.md).

**Status:** P2.2.3 is approved for the documented single-process SQLite deployment. Residual limits remain: no distributed workers or durable human approval waiting; non-cooperative handlers and already-started external operations cannot be forcibly undone.

#### P2.2.4.1 — Multi-Agent Orchestration Architecture Audit

**Status:** P2.2.4.2 registry, execution identity and single-owner ownership foundation implemented and verified; awaiting independent review. P2.2.4.3 is not started.

P2.2.4.1 found the current `AgentOrchestrator` plans and executes one bounded sequential AgentTask through the shared ToolRegistry and SecurityAuthority, with no delegation graph. P2.2.4.2 adds a controlled code-defined registry (`orbit.generalist` v1), validated capability/category ceilings, provider/model preference fields and a persisted AgentExecution identity containing owner, agent/version, parent ID (nullable), task, execution ID and optional job ID. The authenticated API lists registry entries and task executions. Agent definitions do not grant consequential tool authority; ToolRegistry and SecurityAuthority remain mandatory.

Ownership columns were added to AgentTask, Conversation and Memory. Existing SQLite rows are backfilled to the established singleton `owner`; legacy tasks map to the one built-in agent version. IDs, content and statuses are preserved. API/service access is owner-scoped. This preserves current single-owner auth and is not multi-user tenant isolation. Agent context is `none`; no private conversation or memory is implicitly shared. Planning retains the current `auto` route and possible configured cloud fallback. Delegation, child jobs, parent/child cancellation, aggregation and parallel execution remain missing.

Checks: backend **124 passed**; desktop **18 passed across 3 files**; TypeScript and production build passed. The disposable legacy-schema test ran `init_db` twice and verified owner/agent backfill and preservation of old row content. See [P2.2.4.2 implementation report](../audits/P2_2_4_2_AGENT_REGISTRY_IMPLEMENTATION.md), [P2.2.4.1 architecture audit](../audits/P2_2_4_MULTI_AGENT_ARCHITECTURE_AUDIT.md), [security review](../audits/P2_2_4_MULTI_AGENT_SECURITY_REVIEW.md), and [architecture recommendation](../audits/P2_2_4_MULTI_AGENT_ARCHITECTURE.md).

**Next:** Wait for independent review and approval before P2.2.4.3. Keep local vision deferred and P2.1.1 screen capture independent.

Initial adversarial findings and their individual remediation status, reproduction tests, and residual side-effect race are recorded in [P2.2.2 adversarial review](../audits/P2_2_2_ADVERSARIAL_REVIEW.md) and [P2.2.2.1 remediation report](../audits/P2_2_2_1_REMEDIATION_REPORT.md).

## Voice and Wake-Word Audit — Prior Preparation Record

**Status at the time of this preparation record:** Investigation only. Wake-word activation was not implemented. No microphone was opened, no model was downloaded, and no dependency was installed. Repository provenance findings are recorded below; no repository/remote was created, and no files were staged, committed, pushed, or deleted.

### Current voice implementation audit

- `apps/desktop/src/hooks/useVoice.ts` uses browser `SpeechRecognition`/`webkitSpeechRecognition` only after the user presses the microphone button. It returns recognized text to the composer; `CommandView.tsx` sends it only after the user submits the form. There is no wake-word detector, automatic "Yes, I'm here" response, persistent mute state, direct `getUserMedia` capture, or explicit microphone permission/status workflow.
- The hook does not set `SpeechRecognition.processLocally`. The Web Speech API default is `false`, allowing the browser to choose local or remote processing. Therefore the current speech-recognition path cannot guarantee that audio stays on-device, even when ORBIT's chat is set to Private/Local Only. The browser error callback also clears the listening indicator without surfacing the specific error.
- The selected `hinglish` value currently maps to `en-IN`; Hindi maps to `hi-IN`. This is not a tested code-switching recognition configuration.
- No `openwakeword`, `sherpa_onnx`, `pvporcupine`, `onnxruntime`, `sounddevice`, `pyaudio`, or `vosk` module is installed in the backend Python 3.13 environment.

### Candidate technology assessment

| Candidate | Verified fit | Constraints / unresolved items |
|---|---|---|
| `sherpa-onnx` — approved evaluation direction | Project documentation lists Windows x64, Python, local keyword spotting, and configurable open-vocabulary phrases. PyPI provides `2.0.4` for CPython 3.13/Windows x64; upstream maintainers confirm Apache-2.0 for the `zh-en-3M` model directory. | The unsigned native wheel's compatibility with this machine's Code Integrity policy is unverified. Model training-data provenance and Whisper ONNX model licensing still require review. Validate "Hey ORBIT"/"ORBIT", CPU/RAM, and Hindi/Hinglish ASR before adoption. |
| `openWakeWord` | Windows uses ONNX Runtime; the pure-Python wheel declares Python `>=3.7`. It processes 16 kHz PCM in short frames and supports training custom phrase models. | Included pretrained models are English-only and CC BY-NC-SA 4.0; do not ship/use them for a commercial distribution without resolving that license. Python metadata is not proof of this workspace's end-to-end Python 3.13 compatibility. |
| Picovoice Porcupine | Official docs list Windows/Python support, custom keyword files, and an AccessKey requirement. | Proprietary service terms, key handling, usage limits, and cost for ORBIT distribution must be confirmed before selection; not adopted. |

No candidate has been installed or microphone-tested. The hardware audit shows Windows 11 x64, Intel i5-10210U (4 cores/8 logical processors), 16 GB RAM, Intel UHD integrated graphics, and an Intel microphone array/Bluetooth headset. This is adequate to evaluate a CPU wake-word model, but CPU, battery, thermal, and false-activation measurements have not been taken; local multilingual ASR may be the larger workload.

### Recommended design and boundaries

1. Begin with an explicitly enabled, visible foreground prototype; request microphone permission, show the selected device and current listening state, and provide a software mute that stops capture (not merely ignores detections). Keep audio in a short in-memory buffer; do not save or transmit microphone audio.
2. Run a small local keyword spotter in a dedicated audio worker. A wake event should only open a voice session and play "Yes, I'm here." It must not create/approve a tool action. Capture the subsequent command separately, use a local ASR model verified for English, Hindi, and code-switching, and send only its text through the existing authenticated API.
3. Keep all tool execution, Emergency Stop, exact-payload approvals, and resume authorization on the backend under `SecurityAuthority`. A completed transcript does not bypass approval. Re-arm only after the reply, with a cooldown/one-trigger-per-session guard and protection against hearing ORBIT's own TTS.
4. Provide explicit states (muted, standby listening, activated, capturing, thinking, speaking, error), visible permission/error details, and a manual typed fallback. If local detection or local ASR is unavailable, report that state rather than silently falling back to remote transcription.

In a browser, microphone access requires user permission and a secure context; page visibility/lifecycle and browser speech-service behavior make dependable background listening unsuitable as a claim. `SpeechRecognition.processLocally` is a possible browser feature in some current Chromium-based releases but remains a separate, capability-checked path with local language-pack requirements; the current code does not use it. A future Tauri system-tray app could keep an opted-in user-session process alive while its window is hidden, but that is not a Windows service and is not implemented. Native Tauri work remains blocked by Code Integrity; do not retry blocked binaries or design around that restriction.

### New GitHub repository preparation

- **Name:** `orbit-personal-ai`
- **Description:** “Local-first personal AI assistant for Windows with voice interaction, private memory, optional Ollama, and approval-gated desktop automation.”
- **Visibility recommendation:** create it as private initially, then consider public only after reviewing the exact initial source set and secret scan. No visibility choice or repository creation has been applied.
- Existing `README.md` already documents backend/desktop setup, tests, and architecture. Before a first release, clarify API-token and `VITE_ORBIT_API_BASE` setup, local Ollama model prerequisites, the current Web Speech API privacy limitation, and that wake-word/background listening is not yet available. Do not describe the current app as always-on.
- Existing `.gitignore` excludes `.env`, `*.key`, `*.pem`, local databases/data, generated media, `node_modules`, and build outputs. Before the first stage, consider ignoring all `.env.*` variants while explicitly retaining `.env.example`, plus certificate/keystore formats (`*.p12`, `*.pfx`, `*.p8`, `*.jks`), local secret/credential directories, logs, backups, and private user data. Keep required example configuration files trackable.
- Desktop `package.json`, Tauri `Cargo.toml`, and `tauri.conf.json` are all at `0.2.0`. Keep these aligned; only tag `v0.2.0` after a reviewed source/secret scan and an approved release build. While pre-1.0, use patch increments for fixes (for example `0.2.1`) and minor increments for compatible features (for example `0.3.0`); do not claim native build verification while it is blocked.
- Pre-release security checklist: review the exact staged file list; confirm `.env` files contain no real values and `.env.example` contains placeholders only; scan for tokens, keys, certificates, credential exports, database contents, conversations/memories, logs, and generated media without printing secret values; confirm `.gitignore` behavior; never put API credentials in frontend source or Vite build variables; and verify no sensitive dangling object is accidentally referenced by the proposed history. Keep the existing Git object database intact.

`gh auth status --hostname github.com` currently reports no authenticated account. When authorized, the interactive web login command is `gh auth login --hostname github.com --web --git-protocol https`; complete the browser/device authorization, then verify with `gh auth status --hostname github.com`. Do not pass tokens on the command line or use `--insecure-storage`. Repository creation and any remote/staging/commit/push operation remain pending separate approval.

The current read-only Git inspection shows all project paths untracked and no GitHub CLI login. The earlier provenance note recorded 226 dangling blobs; read-only checks during this follow-up returned 227 and later 230 after the status-document edits. No Git object-writing or deletion command was run; the count increase is unexplained and could not be distinguished from workspace tooling or concurrent activity. No objects were pruned. Preserve the workspace and every object until reviewed, and recheck the count before any repository operation.

### Next approved implementation sequence

1. Choose the wake-word engine and approve its dependency/model license and distribution terms; choose or separately approve a local ASR model for English, Hindi, and Hinglish.
2. Implement an opt-in foreground prototype with permission, status, mute, local wake detection, command capture, and no silent remote fallback.
3. Add lifecycle/privacy regressions (wake word alone never submits a command; mute stops capture; one activation per cooldown; microphone denial is visible; only authenticated transcript text reaches the backend; SecurityAuthority/approval checks still gate sensitive actions).
4. Measure CPU, memory, false accepts/rejects, Hindi/Hinglish recognition, and audio-device behavior on the actual machine before enabling standby listening by default.
5. Consider tray/start-on-login behavior only after the native build route is approved; do not begin Sprint 3 or claim background readiness beforehand.

Research references: [sherpa-onnx keyword spotting](https://k2-fsa.github.io/sherpa/onnx/kws/), [sherpa-onnx PyPI](https://pypi.org/project/sherpa-onnx/), [openWakeWord PyPI](https://pypi.org/project/openwakeword/), [Porcupine Python quick start](https://picovoice.ai/docs/quick-start/porcupine-python/), [MDN on-device SpeechRecognition](https://developer.mozilla.org/en-US/docs/Web/API/SpeechRecognition/processLocally), [MDN microphone permissions](https://developer.mozilla.org/en-US/docs/Web/API/MediaDevices/getUserMedia), [Tauri system tray](https://v2.tauri.app/learn/system-tray/), and [GitHub CLI authentication](https://cli.github.com/manual/gh_auth_login).

## Wake-Word Phase 2 — Dependency and Model Preparation

**Status:** Approved direction, preparation only. No package was installed, no model was downloaded, no microphone was opened, no Windows policy was changed, and no Git operation or native Tauri integration was performed.

### Refined dependency proposal (not installed)

PyPI metadata for `sherpa-onnx==2.0.4` declares `sherpa-onnx-core==2.0.4` as a required dependency. Do not list the core as a second direct dependency. `sounddevice` declares `cffi` as a dependency; `cffi` in turn requires `pycparser`. Keep both transitive in the direct manifest, but pin and hash them in the generated lock. NumPy remains direct because ORBIT will import/use it for PCM arrays and model input.

| Direct requirement | Exact Windows CPython 3.13 x64 wheel | Size | SHA-256 | License |
|---|---|---:|---|---|
| `sherpa-onnx==2.0.4` | `sherpa_onnx-2.0.4-cp313-cp313-win_amd64.whl` | 2.71 MB | `b2ebde323122c5fc999fc12c86c928366345821b919055b6b46e5d172fea17c8` | Apache-2.0 |
| `sounddevice==0.5.6` | `sounddevice-0.5.6-py3-none-any.whl` | 0.03 MB | `de099612311ad81e55d31ccbd83f43ea6bf4d87b48f9b6ea55a1fbcde0eee4e0` | MIT |
| `numpy==2.2.6` | `numpy-2.2.6-cp313-cp313-win_amd64.whl` | 12.03 MB | `b0544343a702fa80c95ad5d3d608ea3599dd54d4632df855e4c8d24eb6ecfa1c` | BSD-3-Clause |

NumPy `2.2.6` is the conservative recommendation instead of selecting `2.6.0` just because it is newer: NumPy's release notes explicitly support Python 3.10–3.13, and PyPI provides the exact CPython 3.13 Windows x64 wheel above. This establishes package/platform compatibility, **not an ORBIT sherpa integration test**. The backend `.venv` is Python 3.13.14 and currently has none of the proposed voice packages installed. Since installation is not authorized, no candidate has been runtime-tested in this environment; the first approved install must include an import/audio-array/sherpa smoke test before implementation relies on the pin.

Transitive packages for the lock:

| Transitive requirement | Exact wheel | SHA-256 | Reason |
|---|---|---|---|
| `sherpa-onnx-core==2.0.4` | `sherpa_onnx_core-2.0.4-py3-none-win_amd64.whl` | `c4ae7a06bedc35b52f1278c2dbddd5d33758ae0573a11357bcf87577c8502574` | Exact dependency of sherpa-onnx; platform wheel contains native code. |
| `cffi==2.1.1` | `cffi-2.1.1-cp313-cp313-win_amd64.whl` | `1aa5645c30469b09530c4ebca77ebf8f17618293c58f8549cb1a543a50236e7d` | Required by sounddevice; do not make a direct application requirement. |
| `pycparser==3.12` | `pycparser-3.12-py3-none-any.whl` | `a076f3f489b39b43ed13563a1dafe42447445bec2e294154ec5c57fcdda4c85e` | Required by CFFI; do not make a direct application requirement. |

**Native binaries and Code Integrity:** the sherpa wrapper wheel is CPython-specific and includes a native `.pyd`; the `sherpa-onnx-core` wheel has the `py3-none-win_amd64` tag but is still a native Windows x64 payload. NumPy and CFFI also include compiled extensions. The `sounddevice` wheel is tagged pure Python, but its Windows installation bundles `libportaudio64bit.dll` and `libportaudio64bit-asio.dll`; the default is the non-ASIO DLL. The ASIO-enabled binary's licensing clarification is still open in [sounddevice issue #642](https://github.com/spatialaudio/python-sounddevice/issues/642), so do not enable ASIO or redistribute that binary without resolution. All native modules/DLLs are subject to Windows Code Integrity at load time. Their Authenticode signatures, complete dependency DLL inventory, and acceptance under `VerifiedAndReputableDesktop` have **not** been checked. Prior Code Integrity restrictions make sherpa the highest known risk; PortAudio, NumPy, and CFFI are additional unverified native-load risks. Do not load or retry them on this machine, move/copy them, or alter policy. Use only an IT-approved signed distribution or approved build machine, then record hashes, signatures, and Code Integrity event results there. No separate `onnxruntime` package is proposed: the pinned sherpa core supplies its native inference implementation.

### Reproducible lockfile proposal (not created)

There is no Python lockfile in the repository; `backend/requirements.txt` is the existing pinned manifest and `apps/desktop/src-tauri/Cargo.lock` is the existing Rust lockfile. Do not edit either for this preparation. After separate install approval, create a platform-specific `backend/voice-requirements-win-py313.lock` containing exactly the three direct pins and three transitive pins below. The hashes are from PyPI release metadata and target the named Windows CPython 3.13 wheels:

```text
sherpa-onnx==2.0.4 \
    --hash=sha256:b2ebde323122c5fc999fc12c86c928366345821b919055b6b46e5d172fea17c8
sherpa-onnx-core==2.0.4 \
    --hash=sha256:c4ae7a06bedc35b52f1278c2dbddd5d33758ae0573a11357bcf87577c8502574
sounddevice==0.5.6 \
    --hash=sha256:de099612311ad81e55d31ccbd83f43ea6bf4d87b48f9b6ea55a1fbcde0eee4e0
numpy==2.2.6 \
    --hash=sha256:b0544343a702fa80c95ad5d3d608ea3599dd54d4632df855e4c8d24eb6ecfa1c
cffi==2.1.1 \
    --hash=sha256:1aa5645c30469b09530c4ebca77ebf8f17618293c58f8549cb1a543a50236e7d
pycparser==3.12 \
    --hash=sha256:a076f3f489b39b43ed13563a1dafe42447445bec2e294154ec5c57fcdda4c85e
```

Install only after approval with `pip --require-hashes --only-binary=:all: -r backend/voice-requirements-win-py313.lock`; fail rather than build from source or resolve a different wheel. Keep the environment target documented and record the lock-generation tool/version. These hashes are proposed lock inputs, not evidence that any wheel was downloaded or executed.

The proposed six-wheel set is about **32.51 MB** compressed. Together with the two model archives (about **142.18 MB**) and selected runtime models (about **107 MB**), staging needs at least **282 MB**, excluding installed copies, PortAudio extraction, and caches. Keep the 600 MB preparation reserve and measure the actual installed footprint only after authorization.

### Exact model artifacts and sizing

| Use | Source and exact runtime files | License / size |
|---|---|---|
| Wake detection | [Official KWS release archive](https://github.com/k2-fsa/sherpa-onnx/releases/download/kws-models/sherpa-onnx-kws-zipformer-zh-en-3M-2025-12-20.tar.bz2). Start with `encoder-epoch-13-avg-2-chunk-16-left-64.int8.onnx`, `decoder-epoch-13-avg-2-chunk-16-left-64.onnx`, `joiner-epoch-13-avg-2-chunk-16-left-64.int8.onnx`, `tokens.txt`, and `en.phone`; generate a local keyword file for `HEY_ORBIT` and `ORBIT` with `sherpa-onnx-cli text2token`. | Apache-2.0 is declared on the author's [ModelScope card](https://www.modelscope.cn/models/pkufool/icefall-kws-zipformer-zh-en-3M-2025-12-20); a sherpa-onnx collaborator confirmed it covers the **whole model directory**, including associated files, in [issue #3802](https://github.com/k2-fsa/sherpa-onnx/issues/3802). The archive is 31.36 MB; full extraction about 38 MB; selected INT8 runtime files/lexicon about 8.45 MB. Training-data provenance is still not disclosed by the model card or issue; do not assume GigaSpeech or any other corpus. |
| Command recognition | [Official Whisper tiny multilingual archive](https://github.com/k2-fsa/sherpa-onnx/releases/download/asr-models/sherpa-onnx-whisper-tiny.tar.bz2), also mirrored at [Hugging Face](https://huggingface.co/csukuangfj/sherpa-onnx-whisper-tiny). Use `tiny-encoder.int8.onnx`, `tiny-decoder.int8.onnx`, and `tiny-tokens.txt` (do not use `tiny.en`, which is English-only). | OpenAI's upstream project declares MIT; its [model card](https://github.com/openai/whisper/blob/main/model-card.md) says training used 680,000 hours of audio/transcripts collected from the internet, but does not publish an item-level corpus/source-rights inventory. The sherpa-converted Hugging Face model has no license metadata. Preserve the upstream notice, but treat the converted ONNX artifact's redistribution grant as unverified until documented by its publisher. Archive is 110.82 MB; selected INT8 files about 98.81 MB. Hindi is in multilingual scope; Hinglish accuracy is unverified. |

The two model archives total **142.18 MB** compressed; selected runtime model files total about **107 MB**. The proposed Python wheel set totals about **32.51 MB** compressed. Archives + selected model files + wheels therefore need at least **282 MB** before installed/unpacked package copies, PortAudio, and caches. Reserve **600 MB** for preparation and benchmarking; actual installed footprint must be measured. Delete unused FP32 variants and test WAVs from runtime staging after their checksums/licenses are recorded.

**Rights assessment:** The KWS model has an Apache-2.0 declaration from its author and an explicit upstream collaborator confirmation that it covers the model directory; training corpus and data-rights provenance remain undisclosed. Whisper's upstream project is MIT, but its documented training description is broad internet-collected data with no item-level sources/rights list, and the converted ONNX repository has no license metadata. These distinctions matter most before public redistribution or commercial packaging; retain notices and obtain artifact-specific confirmation before bundling. Package licenses: sherpa-onnx/core Apache-2.0, sounddevice MIT, PortAudio MIT, NumPy BSD-3-Clause, CFFI MIT, and pycparser BSD-3-Clause.

### Microphone and local TTS selection

- **Capture candidate:** `sounddevice==0.5.6` with PortAudio, requesting mono PCM at 16 kHz. The current sherpa examples use sounddevice-style input streams; use a bounded callback/queue and fail visibly if the endpoint cannot provide or be converted to the model rate. Capture must open only after an explicit authenticated user action and OS permission. Muting closes the input stream and discards buffered frames.
- **TTS candidate:** reuse the existing `window.speechSynthesis` path in `apps/desktop/src/hooks/useVoice.ts` for the fixed confirmation “Yes, I'm here.” No new TTS dependency or model. Verify an installed Windows voice is available and local; if not, report TTS unavailable rather than calling a cloud service. The browser/WebView voice inventory has not been checked.

### Independent module and event design

Proposed Python package boundary: `backend/app/voice/` with `contracts.py`, `service.py`, `state_manager.py`, `microphone_capture.py`, `wake_word_detector.py`, `command_recorder.py`, and `local_speech_recognizer.py`. Use Python `Protocol` interfaces, an `Enum` for state, immutable typed event records, and an async event queue. A future host adapter may be a Tauri sidecar; no native integration is part of this phase.

- `MicrophoneCapture.open(config) -> AsyncIterator[PcmFrame]`, `close()`: owns the selected device and emits ephemeral mono frames only to local consumers.
- `WakeWordDetector.process(frame) -> WakeMatch | None`, `reset()`: consumes frames only in `STANDBY`; emits a match with phrase, score, and monotonic timestamp; has no API, tool, approval, or chat dependency.
- `CommandRecorder.start()`, `feed(frame)`, `finish() -> EphemeralAudio`: starts only after wake confirmation; initially ends after local RMS/silence hangover or a hard duration cap (no extra VAD model/dependency); does not write recordings to disk.
- `LocalSpeechRecognizer.transcribe(audio, language_hint) -> TranscriptResult`: runs multilingual Whisper locally, returns text/language/confidence, and releases audio buffers after transcription.
- `VoiceStateManager.transition(event) -> VoiceState`: enforces legal transitions, one activation per session, a cooldown, and a fail-closed `ERROR`.
- `VoiceService.enable()`, `mute()`, `disable()`, `status()`, `events()`: orchestrates the modules and exposes only status, wake, transcript, and error events. It has no chat/tool execution capability and never serializes PCM.

Typed UI events: `StateChanged(state, reason_code)`, `MicrophoneStatus(permission, device_label, muted)`, `WakeDetected(phrase, score, session_id)`, `CommandReady(transcript, language, confidence, session_id)`, and `VoiceError(code, safe_message, recoverable)`. No event contains audio samples or filesystem paths. On `CommandReady` only, the desktop calls the existing authenticated `orbitApi.sendChat`; voice defaults to local/private routing. The backend remains responsible for Emergency Stop, SecurityAuthority, and exact-resource approvals; Resume remains an explicit existing UI workflow.

States and primary transitions: `DISABLED` (startup/default, no capture) → user enables/permission granted → `STANDBY` → one valid wake → `WAKE_DETECTED` → confirmation ends → `LISTENING` → utterance ends → `PROCESSING` (local ASR, then authenticated text chat) → `SPEAKING` → flush TTS echo/cooldown → `STANDBY`. Any permission/device/model/ASR/API failure enters `ERROR`, stops capture, and displays a specific message; retry requires user action. A globally visible latched mute immediately closes capture and returns to `DISABLED`. Ignore detections outside `STANDBY`, pause/ignore KWS during TTS, drain buffered audio before re-arming, and begin with a 3-second post-response cooldown subject to false-trigger tests.

### Implementation order after approval

1. Define typed contracts/events and implement `VoiceStateManager` first; test legal/illegal transitions, cooldown, one activation, mute, and fail-closed errors without audio.
2. Implement `MicrophoneCapture` behind an injectable capture protocol and `VoiceService` orchestration; require an explicit enable action, close the stream on mute/disable/error, and test with fake frame sources.
3. Implement `WakeWordDetector` as a local sherpa adapter consuming frames only in standby. A detected phrase may emit `WakeDetected` only; tests must prove it cannot call chat, tools, or SecurityAuthority operations.
4. Implement bounded `CommandRecorder` using local silence endpointing, with no disk persistence; test duration, silence, buffer disposal, and no repeated activation.
5. Add `LocalSpeechRecognizer` with separate English, Hindi, and Hinglish corpora/tests; measure latency and transcription quality before connecting transcripts to the existing authenticated chat client.
6. Add the host/UI event bridge for status, permission errors, and persistent mute. Send only completed transcript text; preserve the backend's SecurityAuthority, Emergency Stop, and approval enforcement. Keep transport behind an adapter so browser testing does not claim native background capability.
7. Only on an IT-approved machine, run microphone, false-trigger, CPU/RAM, Code Integrity, and complete security regression checks; no always-on/background claim until those pass.

### Benchmark and acceptance procedure

1. On the i5-10210U, record a 10-minute no-capture baseline, then a 30-minute KWS-only standby run with one inference thread. Sample Windows total CPU and voice-process CPU, private working set/RSS, and process CPU time once per second; report mean and p95. Proposed standby target: **≤5% total CPU average**; this is a target, not a measured result. Record KWS-only RSS rather than claiming a value from model file sizes.
2. Separately time local ASR on labelled English, Hindi, and Hinglish utterances; report real-time factor (inference seconds/audio seconds), transcription error, peak RSS, and startup delay. Repeat with Ollama idle and active to expose CPU contention; do not put Whisper ASR in the standby loop.
3. Measure wake latency and false accepts with at least 100 positive examples per phrase across speakers/distances/noise, plus at least two hours of negative room audio. Report misses, false accepts/hour, latency p50/p95, and threshold per phrase. Use recordings only for the test, keep them local, and delete them after review.
4. Verify mute closes the capture stream, permission denial is visible, no audio is written/logged/transmitted, and only transcript text reaches the existing API. Test Emergency Stop and approval flows with the existing backend regression tests; never approve or execute a real sensitive action in these tests.

No performance, microphone, Code Integrity, or model-runtime test was run in this preparation phase. Native sherpa and PortAudio artifacts remain unverified under the enforced Windows policy. Do not install or download until the user separately approves it and IT provides an approved execution route.

Phase 2 references: [sherpa-onnx PyPI metadata](https://pypi.org/pypi/sherpa-onnx/2.0.4/json), [sherpa-onnx-core PyPI metadata](https://pypi.org/pypi/sherpa-onnx-core/2.0.4/json), [sounddevice PyPI metadata](https://pypi.org/pypi/sounddevice/0.5.6/json), [NumPy 2.2.6 release notes](https://numpy.org/doc/stable/release/2.2.6-notes.html), [CFFI PyPI metadata](https://pypi.org/pypi/cffi/2.1.1/json), [pycparser PyPI metadata](https://pypi.org/pypi/pycparser/3.12/json), [sherpa-onnx KWS model details](https://k2-fsa.github.io/sherpa/onnx/kws/pretrained_models/), [sherpa Whisper model export/variants](https://k2-fsa.github.io/sherpa/onnx/pretrained_models/whisper/export-onnx.html), [Whisper training/model card](https://github.com/openai/whisper/blob/main/model-card.md), [sherpa Code Integrity report](https://github.com/k2-fsa/sherpa-onnx/issues/4011), [KWS license clarification](https://github.com/k2-fsa/sherpa-onnx/issues/3802), [sounddevice Windows DLL details](https://python-sounddevice.readthedocs.io/en/0.5.6/installation.html), [PortAudio binaries](https://github.com/spatialaudio/portaudio-binaries), [ASIO binary license question](https://github.com/spatialaudio/python-sounddevice/issues/642), and [OpenAI Whisper MIT license](https://github.com/openai/whisper/blob/main/LICENSE).

## P2.2.4.3 — Independent Agent Registry & Ownership Verification

**Status:** Independent review completed. The P2.2.4.2 registry and single-owner identity foundation is conditionally approved for its current single-agent scope. Delegation remains gated.

- Verification report: `docs/audits/P2_2_4_3_INDEPENDENT_VERIFICATION.md`.
- Backend: 124 passed. Desktop: 18 passed across 3 files. TypeScript and production build passed. An isolated partially migrated SQLite probe passed. Pytest emitted a non-fatal cache-write permission warning.
- No source, schema, dependency, or production database changes were made during review. No files were staged, committed, or pushed.
- Medium finding: existing agent ID/version pairs do not have immutable content fingerprints; a future code release could reuse a version with changed definition contents. Enforce immutable versions before delegation.
- Medium known limitation: `auto` planner routing can fall back to configured cloud inference; establish persisted local/cloud privacy ceilings before sharing context with child agents.
- Low finding: individual ToolExecution audit rows do not directly reference AgentExecution. Add correlation before delegated per-step audit is required.
- No critical or high finding was confirmed. P2.2.4.4 delegation and P2.2.4.4 implementation were not started.

## P2.2.4.3.1 — Registry and privacy remediation

**Status:** Implemented; verification complete. Awaiting review. Delegation remains unimplemented.

- Added canonical SHA-256 agent definition fingerprints and an immutable SQLite ID/version ledger. AgentTask and AgentExecution persist fingerprints; changed contents under the same version are rejected. Legacy tasks without a reconstructable fingerprint remain readable but fail closed for execution and require re-planning.
- Persisted `local_only` / `cloud_allowed` ceilings on plans and executions. New plans default to local-only. The provider router enforces the ceiling at dispatch; local-only prevents `auto` cloud fallback, private conversation routing remains local, and missing/unknown metadata fails closed.
- Added nullable `ToolExecution.agent_execution_id` foreign-key linkage and index. Synchronous/background tool attempts carry validated server-side execution identity; existing audit rows remain unlinked and append-only.
- Backend: 131 passed. Desktop: 18 passed across 3 files. TypeScript and production build passed. Migration probes used disposable SQLite databases. Pytest emitted a non-fatal cache permission warning.
- Full details: `docs/audits/P2_2_4_3_1_REMEDIATION.md`.
- No changes staged, committed, pushed, or discarded. P2.2.4.4 was not started.
- Current gate: wait for independent review and approval of P2.2.4.3.1 before any P2.2.4.4 delegation work.

## P2.2.4.3.1 — Independent verification outcome

**Recommendation: CONDITIONAL APPROVAL** for the single-owner, single-process scope. No critical, high, or medium findings were confirmed. Low finding L-01: `ToolExecution.agent_execution_id` declares `ON DELETE SET NULL`, but the append-only update trigger blocks the FK action, so deleting a linked AgentExecution fails and preserves the link. This does not block delegation if execution rows remain retained; it blocks any deletion/pruning feature until behavior is aligned/documented. Full evidence: `docs/audits/P2_2_4_3_1_INDEPENDENT_VERIFICATION.md`.

Verification: backend 131 passed; desktop 18 passed across 3 files; TypeScript and production build passed; `git diff --check` passed. One non-fatal pytest cache-write warning and Git environment warnings were observed. No staging, commit, push, source edits, or delegation work occurred during the review.

Next gate: user approval of the independent verification. P2.2.4.4 remains unauthorized.

## P2.2.4.4 — Multi-agent delegation architecture audit

**Status:** Architecture audit and design documents completed. Delegation is not implemented and remains disabled pending explicit approval of the design and separately authorized implementation milestones.

- Inspected the controlled versioned agent registry, AgentTask/AgentExecution lifecycle, ToolRegistry/SecurityAuthority, provider privacy boundary, SQLite job service/worker and fencing, task reservations, approvals, cancellation/recovery, audit linkage, API, and current desktop agent UI.
- Confirmed ORBIT remains a single-agent sequential executor. It has no canonical parent-child delegation edge, durable parent wait/resume state, step checkpoint/resume contract, durable child approval wait, child context grant, or tree cancellation.
- Recommended a canonical owner-scoped `AgentDelegation` edge, server-derived parent identity, immutable child definition pinning, transactional/idempotent child admission, strict permission and privacy intersections, and sequential child execution on the current SQLite worker. No Redis, Celery, parallel inference, or additional provider is proposed.
- Parent work must yield its job lease and task reservation while a child runs. Durable checkpoints, non-claimable waiting states, child-bound approvals, and restart reconciliation are prerequisites before delegation can be enabled.
- Preserve append-only ToolExecution audit linkage and retain AgentExecution history; deletion/pruning remains incompatible with the existing trigger behavior.
- Proposed bounded limits and a staged future implementation sequence are design values only and require policy review.
- Full documents: `docs/audits/P2_2_4_4_MULTI_AGENT_DELEGATION_AUDIT.md`, `docs/audits/P2_2_4_4_MULTI_AGENT_DELEGATION_ARCHITECTURE.md`, and `docs/audits/P2_2_4_4_MULTI_AGENT_DELEGATION_SECURITY_REVIEW.md`.
- No application source, schema, migration, test, or dependency changes were made for this audit. Existing uncommitted P2.2.4.3.1 changes were preserved. Nothing was staged, committed, or pushed.
- **Next gate:** obtain explicit approval of this architecture before any implementation. P2.2.4.5 has not started.

## P2.2.4.4.1 — Independent architecture review

**Verdict: CONDITIONAL APPROVAL of the sequential SQLite architecture direction only. Implementation is blocked pending design revision and explicit approval.**

- Independent read-only review compared the P2.2.4.4 documents against the current orchestrator, worker, fencing, task reservation, registry, provider privacy boundary, ToolRegistry/SecurityAuthority, approval models, audit linkage, and earlier P2.2 reliability/security reports.
- High blockers: (1) stable logical AgentExecution identity and checkpoint semantics across parent resume are unresolved; (2) parent job lease, AgentTask reservation, checkpoint, wait transition, and child eligibility need one atomic safe yield boundary; (3) the complete parent/child/edge/job/task/execution state-transition matrix and CAS race winners are unspecified.
- Medium design issues: define one-step/multi-child idempotency shape; stable root identity and nested limit accounting; exactly-once DailyPolicyLimit charging for duplicate requests; approval-safe child execution ordering; and context-grant snapshot/revocation semantics.
- The proposed permission/privacy intersections, server-derived identity, sequential worker use, additive lineage design, and append-only audit retention are compatible in direction, provided they are implemented at dispatch and all owner/fence/approval checks remain mandatory.
- Review report: `docs/audits/P2_2_4_4_1_INDEPENDENT_ARCHITECTURE_REVIEW.md`.
- No application source, schema, migration, test, or dependency changes were made. Existing uncommitted work was preserved; nothing was staged, committed, or pushed. No delegation implementation began.
- **Next gate:** revise the architecture to resolve H-01 through H-03, then obtain explicit approval before implementation. P2.2.4.5 remains unstarted.

## P2.2.4.4.2 — Delegation architecture blocker resolution

**Status:** Design correction completed; delegation remains unimplemented and awaits explicit approval.

- Resolved H-01 with one stable `AgentExecution` per logical task across worker attempts and lease generations, separate append-only attempt identities, monotonic append-only checkpoint revisions, an exact resume marker, and fail-closed handling for a `dispatching` checkpoint with uncertain side effects.
- Resolved H-02 with a single SQLite `BEGIN IMMEDIATE` parent-yield transaction that validates job and task fences, persists the checkpoint, creates child records, moves the parent to waiting, clears the matching parent lease/reservation, and exposes queued children only at commit. The design requires heartbeat renewal of job and task leases to become one transaction before implementation.
- Resolved H-03 with parent/child lifecycle transitions, CAS predicates, terminal precedence, and crash/race outcomes. `recovery_required` is nonclaimable; only a proven-safe checkpoint can return to queued execution.
- Closed medium design questions with deterministic ordered child batches and request hashes; immutable root-scoped nested limits; a five-child/day delegation budget charged transactionally with no post-commit refunds; exact child-run approval binding; and context-grant revalidation/revocation semantics.
- Proposed conservative ceilings: depth 2, 3 children per parent, 8 descendants and active jobs per root, one active inference, 5 new child executions per owner/day, 300-second child execution, 600-second parent wait, 300-second approval wait, 900-second root deadline, 4,000-character input/context and 2,000-character child result.
- Full design and transition matrix: `docs/audits/P2_2_4_4_2_DELEGATION_DESIGN_REMEDIATION.md`.
- No application source, schema, migration, test, or dependency changes were made. Existing uncommitted work was preserved; nothing was staged, committed, or pushed.
- **Next gate:** explicit approval of this design before the first checkpoint/yield implementation milestone. P2.2.4.5 has not started.

## P2.2.4.5 — Durable execution foundation

**Status:** Implemented and regression-tested. Child delegation remains unimplemented and disabled. This is not a production-readiness claim.

- Background heartbeat now renews the job lease and matching AgentTask reservation in one SQLite `BEGIN IMMEDIATE` transaction, using one shared expiry and owner/token/generation/live-lease CAS checks. Either both rows renew or both updates roll back; transient storage errors fence further dispatch.
- A background AgentTask retains one logical `AgentExecution` ID across worker attempts. New append-only `AgentExecutionCheckpoint` records persist a monotonic version, phase, step cursor, task digest, owner/job/task/execution IDs, and job/reservation generations. SQLite triggers reject checkpoint update/delete.
- Background orchestration checkpoints step intent before dispatch and persists step completion plus cursor after a returned result. Recovery resumes the same execution only from a valid `ready`, `attempt_started`, or `step_completed` checkpoint. An unresolved `dispatching` checkpoint is marked uncertain and never automatically replayed.
- Added isolated tests for atomic renewal/rollback, transient DB failure, stale generation, checkpoint append-only/order, duplicate resume, cancellation/Emergency Stop recovery, and a real JobWorker/AgentOrchestrator resume after a committed step checkpoint. Migration tests verify additive/idempotent columns/table while preserving legacy records.
- Verification: backend **142 passed** (`python -m pytest -p no:cacheprovider -q`); desktop **18 passed across 3 files** (`npm.cmd test`); TypeScript check and production build passed (`npm.cmd run build`); `git diff --check` passed. Tests used disposable SQLite files; no production DB or live external action was exercised.
- Report: `docs/audits/P2_2_4_5_DURABLE_EXECUTION_FOUNDATION.md`. README and TECH describe checkpoint/recovery semantics and the uncertainty boundary.
- Known limits: synchronous Python/OS/provider operations cannot be forcibly rolled back; unresolved external effects fail closed. Legacy executions without valid checkpoint history are not resumed. Durable human approval waiting and delegation remain absent. Only the documented single-process SQLite worker scope is supported.
- The implementation and accumulated P2.2.4.3.1/P2.2.4.4 design documents were committed and pushed to `origin/main` as `2644a2a` (`feat: add durable agent execution foundation`). The worktree was clean after the push.
- **Next gate:** independent verification of this foundation; this milestone does not enable delegation.

## P2.2.4.5.1 — Independent verification and final reliability gate

**Status:** Review completed against fetched `origin/main` revision `2644a2a53b59424d0aa950d017181537a5373d47`. Its original **CONDITIONAL APPROVAL** test conditions were closed in P2.2.4.5.2 below. No Critical or High implementation defect was confirmed.

- Backend suite: `python -m pytest -p no:cacheprovider --basetemp=.pytest-p2-2-4-5-1 -q` — **142 passed**. A first run with pytest’s default temp directory failed during setup because Windows denied access (24 passed, 118 setup errors); the writable in-repository temp rerun completed successfully.
- Desktop suite: `npm.cmd test` — **18 passed across 3 files** after the sandboxed esbuild attempt was denied parent-directory access.
- TypeScript and production build: `npm.cmd run build` — passed (`tsc` and Vite; 1,590 modules transformed).
- Migration/concurrency evidence: the full backend run includes disposable legacy-schema migration tests (including repeated `init_db` calls and preservation checks), 250-row bounded recovery, concurrent recovery/claiming, lease rollback, duplicate resume, and the real worker/orchestrator checkpoint-resume test.
- Known verification limits: no physical Windows/Tauri/WebView2 run, no production database, no live external side effects, and no guarantee for multiple worker processes. The implementation intentionally fails closed when a dispatch may have happened but its completion checkpoint is absent.
- Detailed evidence, findings, and conditions are in `docs/audits/P2_2_4_5_1_INDEPENDENT_VERIFICATION.md`.

## P2.2.4.5.2 — Durable execution test-gap closure

**Status:** Completed. The P2.2.4.5.1 Medium test conditions M-01 and M-02 are closed by isolated backend regressions. Final recommendation: **APPROVE** for the existing single-process SQLite deployment scope, based on automated verification. No application runtime source, schema, migration, dependency, or production data was changed.

- Added tests for atomic rollback when execution identity/ready-checkpoint creation fails; safe recovery from an initial ready checkpoint; interruption at the dispatch boundary; a mocked external dispatch with no persisted `step_completed`; and terminal-checkpoint transaction failure followed by safe recovery without duplicate dispatch.
- Added direct task-step mutation, checkpoint digest/phase corruption, out-of-range cursor, stale-version append, duplicate-version constraint, and SQLite foreign-key integrity tests. These assert fail-closed outcomes and no replay/dispatch for invalid resume state.
- Focused new regression group: **10 passed, 55 deselected** (`python -m pytest -p no:cacheprovider --basetemp=.pytest-p2-2-4-5-2-focused5 -q tests/test_jobs.py -k "execution_identity_and_ready or real_dispatch_then or dispatch_boundary_crash or terminal_checkpoint_commit_failure or corrupt_checkpoint or invalid_checkpoint_cursor or checkpoint_versions_reject or ready_checkpoint_recovers"`).
- Complete backend suite: **152 passed in 63.83s** (`python -m pytest -p no:cacheprovider --basetemp=.pytest-p2-2-4-5-2-final2 -q`).
- Desktop suite: **18 passed across 3 files** (`npm.cmd test`). TypeScript and production build passed (`npm.cmd run build`, 1,590 Vite modules transformed).
- `git diff --check` passed. Pytest used a disposable temp directory under `backend/` because the host default temp directory is denied; temporary test files were removed afterward.
- The full crash after a real external effect is represented with a mocked dispatch; no live external action was performed. A crash after dispatch with no committed completion remains classified as uncertain and is not replayed. Physical Windows/Tauri/WebView2 behavior and multi-process SQLite worker guarantees remain outside this automated gate.
- Detailed methodology and case-by-case evidence: `docs/audits/P2_2_4_5_2_VERIFICATION_REPORT.md`.

## P2.2.4.6 M1 — Deterministic child admission foundation

**Status:** Implementation complete; end-to-end multi-agent delegation remains disabled and incomplete. This milestone does not authorize or implement child execution, parent resumption, public delegation APIs, context sharing, or parallel inference.

- Added an internal `admit_children` service that derives and verifies parent identity from the persisted execution, task reservation and live job fence. It validates immutable enabled registry versions and explicit parent child allowlists; the shipped default agent still denies delegation.
- One SQLite `BEGIN IMMEDIATE` transaction persists an immutable idempotency request, bounded child tasks/execution identities/queued jobs/lineage edges, a versioned waiting-child checkpoint, and the parent waiting transition with matching reservation/job lease release. Rollback also refunds the in-transaction daily quota update.
- Child capabilities, tool categories, provider preference and privacy are bounded by the parent. Context sharing is fixed to none. `agent_delegate` quota is fail-closed when absent/disabled/exhausted; maximum batch/children per parent is 3, root depth is 2, root descendants and active jobs are capped at 8, and owner queue admission follows configured `ORBIT_JOB_MAX_PENDING` (default 100, valid 1-1000), using the same pending states as ordinary jobs. Child objectives are limited to 2,000 characters each / 4,000 per batch.
- The worker excludes delegated child job types from claims. Parent cancellation and Emergency Stop cancel admitted queued children and retain append-only lineage. No child tool can run from these records.
- Focused M1 tests: **10 passed**; full backend suite: **162 passed in 84.27s**. Desktop: **18 passed across 3 files**; TypeScript and production build passed (1,590 modules). `git diff --check` passed. Disposable SQLite only; no external effects or production DB use.
- Report: `docs/audits/P2_2_4_6_M1_CHILD_ADMISSION_IMPLEMENTATION.md`. No stage, commit or push was performed.
- **Next gate:** review this M1 implementation before authorizing a later child-execution milestone.

## P2.2.4.6 M1.1 — Child lineage and queue-capacity blockers

**Status:** Narrow remediation implemented and regression-tested. Delegation remains disabled; this does not add public admission, child execution, child-job claiming, or parent resumption.

- Ordinary synchronous orchestration, ordinary background enqueue, and the atomic AgentTask reservation update reject tasks with an owner-matched admitted delegation edge (or an admitted/parented execution identity). Rejection occurs before task, execution, checkpoint, job, or quota mutation. The reservation SQL also checks owner and edge in the same update predicate.
- Child admission reads the canonical `job_max_pending` setting and uses `JobService`'s owner-scoped `queued` / `running` / `retry_wait` accounting. Under `BEGIN IMMEDIATE`, it computes capacity after the fenced parent moves to `waiting_children`; the write lock serializes competing admissions with ordinary enqueue.
- Parent checkpoint admission now requires matching job/task IDs, exact current lease and reservation generations, and an explicitly safe checkpoint phase. This closes the review's checkpoint-provenance gap for M1 admission.
- Tests cover the reproduced sync consumption path, ordinary enqueue/reservation rejection with unchanged lineage, configured capacities 25/100/125 at and beyond the boundary, concurrent capacity-2 admissions, and trigger-injected failure rollback.
- Report: `docs/audits/P2_2_4_6_M1_1_BLOCKER_REMEDIATION.md`. Nested root-edge cross-checking and representative pre-M1 migration coverage remain deferred; no historical lineage is inferred. No stage, commit, or push was performed.

## P2.2.4.6 M1.3 — Lineage and migration assurance

**Status:** Targeted assurance implemented and tested. Delegation remains disabled; child execution, worker claiming and parent resumption remain unavailable.

- Nested admission now proves a non-root parent through exactly one canonical incoming `AgentDelegation` edge. It checks owner, parent/child execution and task identity, child job, root, depth, definition/privacy identity, request linkage, yielded ancestor state, and the append-only waiting-child checkpoint. Missing, cross-owner, mismatched, stale, or ambiguous edge state fails closed inside the `BEGIN IMMEDIATE` admission transaction.
- A representative pre-M1 SQLite DDL fixture was exported by running the committed P2.2.4.5.2 revision `eb6d089dcc8a167f0fb0cee8d1fbdd9954c6adc2` `init_db` against an empty disposable database. Migration tests preserve representative conversations/messages, memory, tasks, executions, jobs, checkpoints, and audit rows; root executions are self-rooted; an execution with an unprovable missing parent remains root-null and cannot satisfy the root admission predicate. Re-running migration is idempotent; indexes, constraints, FKs and `foreign_key_check` are verified.
- Focused nested lineage/migration tests: **10 passed**; focused delegation + jobs: **91 passed**; full backend: **178 passed**. Desktop, TypeScript, production build, and `git diff --check` results are recorded in `docs/audits/P2_2_4_6_M1_3_LINEAGE_MIGRATION_ASSURANCE.md`.
- No migration implementation was changed; fixture provenance and additive upgrade behavior are documented. The SQLite `ALTER TABLE` limitation remains: existing `agent_executions` tables do not gain a `root_execution_id` FK from this additive migration. Runtime checks remain mandatory.
- No stage, commit, push, reset, cleanup, or discard was performed.

## P2.2.4.6 M1.5 — Child-batch integrity remediation

**Status:** Implemented and regression-tested. Delegation remains disabled; child execution, worker claiming, public admission, and parent resumption remain unavailable.

- A shared validator now checks persisted batches inside the existing `BEGIN IMMEDIATE` transaction for both nested admission and idempotent replay. It requires exactly `child_count` edges with contiguous ordered ordinals, validates owner and parent/root/step/checkpoint identity, verifies each child task, execution, and job linkage against its edge, checks pinned registry fingerprints and permission/privacy ceilings, and reconstructs the canonical ordered request digest from persisted task objectives.
- Each new immutable request stores an ordered manifest of generated delegation/task/job/execution IDs. Startup adds the nullable manifest column to existing M1 SQLite databases without rewriting old request rows. A legacy request with no manifest fails closed for nested admission/replay; no historical child identity is inferred or silently repaired.
- Replay returns the original complete batch only when the persisted request, yielded checkpoint, edges, tasks, executions, jobs, and digest agree. It rejects incomplete or inconsistent rows without repairing them, changing parent/checkpoint state, or charging quota. A valid concurrent replay remains serialized and does not double-charge.
- Added adversarial tests for changed child content, missing and extra edges, duplicate child agent identity, replaced child task identity, reordered membership, parent/root/depth/owner/request/checkpoint drift, child execution mismatch, definition-version mismatch, permission/privacy widening, context widening, valid concurrent replay, injected admission rollback, and safe additive migration of an earlier M1 database. Existing M1/M1.1 and historical migration tests remain in the suite.
- Focused integrity tests: **21 passed**; delegation suite: **47 passed**; delegation + jobs: **112 passed**; full backend: **199 passed**. Desktop: **18 passed across 3 files**; TypeScript check and production build passed (1,590 modules). `git diff --check` passed.
- One additive nullable SQLite column and no dependency changes. README and TECH now describe the integrity checks and keep the disabled-feature limits explicit. Full details: `docs/audits/P2_2_4_6_M1_5_CHILD_BATCH_INTEGRITY_REMEDIATION.md`.
- Existing additive-migration FK limitation remains: `root_execution_id` does not gain a self-FK on upgraded SQLite databases. Runtime lineage checks remain mandatory. No stage, commit, push, reset, cleanup, or discard was performed.

## P2.2.4.6 M1.7 — Delegation status integrity remediation

**Status:** Shared lifecycle validation implemented; delegation remains disabled. No public admission API, child worker claiming/execution, parent resumption, or parallel inference was added.

- Nested admission and idempotent replay now use the same persisted child-batch lifecycle predicate inside the existing `BEGIN IMMEDIATE` transaction. A successful result requires an `admitted` edge and either a coherent queued child (planned task, admitted execution, no lease/worker/cancellation/retry/terminal metadata) or a coherent running child with matching owner/generation and live, bounded job/task leases. Parent execution/task/job and the exact waiting-child checkpoint must still be in the yielded state already required by the batch validator.
- The current M1 state machine creates edges as `admitted`; owner cancellation and Emergency Stop transition them to `cancelled` while terminalizing the yielded parent and admitted children. No current source path transitions an edge to `running`, `failed`, or `expired`; such values are rejected. A coherent running child record with an admitted edge is retained for nested lineage validation. The child worker remains unable to claim these jobs.
- Regression coverage includes the M1.6 cancelled-edge replay, failed/expired/unsupported-running edge states, mixed edge states, nested/replay lifecycle parity, retry-wait/cancellation-requested children, expired leases, valid replay/nested admission, concurrent replay without double quota, and unchanged protected-state snapshots after rejection.
- Focused lifecycle/integrity/lineage selection: **38 passed, 20 deselected**; delegation plus jobs: **123 passed**; full backend: **210 passed**. Desktop: **18 passed across 3 files**; TypeScript and production build passed. The initial full backend run found two test-fixture issues (missing queued cancellation metadata rejection and an illegal direct SQLite state transition); both were corrected before the final passing run. `git diff --check` passed. Full commands and results are in the M1.7 report.
- No schema migration or dependency change. Report: `docs/audits/P2_2_4_6_M1_7_DELEGATION_STATUS_REMEDIATION.md`. Existing additive-migration self-FK limitation and single-process SQLite scope remain. Next gate: review this remediation; M2 is not started.

## P2.2.4.6 M1.8 — Independent lifecycle verification

**Status:** **BLOCK**. The M1.6 cancelled-edge replay is independently verified as fixed, but M1.7 lifecycle integrity has one remaining Medium finding. M2 remains unauthorized and unstarted.

- The shared validator is used by replay and nested admission inside the service transaction. The exact cancelled-edge replay rejects and preserves protected state. Failed/expired/unsupported edge statuses and inconsistent child job states are also covered by disposable-SQLite regressions.
- An independent disposable-database probe changed a queued child's job and execution ownership generations from their admission value `0` to `5`, without changing the queued/planned/admitted statuses or adding a worker/lease. Idempotent replay still returned one child ID. The queued lifecycle predicate does not currently validate ownership-generation or attempt/start metadata, although M1 admission initializes generation and attempt values to zero and child jobs cannot be claimed.
- The gap has no current tool-dispatch route because delegated child jobs remain excluded from worker claims, but it violates fail-closed lifecycle integrity. Close and independently verify the queued generation/attempt invariant before M1 can be approved.
- Verification: focused lifecycle/integrity **38 passed**; cancelled-edge case **1 passed**; delegation + jobs **123 passed**; full backend **210 passed**; desktop **18 passed across 3 files**; TypeScript and production build passed. Full details and reproduction: `docs/audits/P2_2_4_6_M1_8_INDEPENDENT_VERIFICATION.md`.
- No application code, schema, migration, dependency, test, or feature changes were made. Only the independent report and this status entry were added; existing worktree changes were preserved. No Git operations were performed.

## P2.2.4.6 M1.9 — Queued generation integrity remediation

**Status:** Implemented and regression-tested. Delegated child execution, worker claiming, public admission, parent resumption, and M2 remain unavailable.

- New immutable child manifests pin initial job ownership, AgentExecution ownership, and AgentTask reservation generations to zero. Queued validation now requires those exact generation values and initial no-claim metadata (no reservation/worker token or lease, zero job attempts, no start/retry/cancellation/completion state).
- Job ownership generation and AgentExecution ownership generation remain equal during a claimed run; task reservation generation is a separate ownership domain and is not required to equal the job generation. The running-state predicate requires positive matching job/execution generations, a positive task reservation generation, live bounded leases, tokens, and start/attempt metadata.
- M1.5 identity-only manifests remain compatible only for the exact unclaimed generation-zero queued state. Missing identity manifests and malformed/partial generation pins fail closed. No schema migration or dependency was added.
- Tests cover independent and combined job/execution generation tampering, task reservation generation drift, stale generation, malformed/missing pins, valid legacy replay at zero, valid queued replay, valid nested admission with distinct job/task generations, concurrency/quota behavior, and state preservation after rejection.
- Verification: generation-focused **11 passed**; lifecycle/lineage/migration-focused **50 passed**; delegation + jobs **133 passed**; full backend **220 passed**; desktop **18 passed across 3 files**; TypeScript and production build passed. `git diff --check` is recorded in the M1.9 report.
- Report: `docs/audits/P2_2_4_6_M1_9_GENERATION_INTEGRITY_REMEDIATION.md`. Existing single-process SQLite and additive self-FK limitations remain. No changes were staged, committed, or pushed.

## P2.2.4.6 M1.11 — Running checkpoint provenance remediation

**Status:** Implemented and regression-tested. Delegation remains disabled; child execution, worker claiming, public admission, and parent resumption remain unavailable.

- The durable execution path creates or resumes an AgentExecution and appends its first/current checkpoint in one `BEGIN IMMEDIATE` transaction before orchestration dispatch. There is no supported running-without-checkpoint transition. Current running phases are `ready`, `attempt_started`, `dispatching`, and `step_completed`; `terminal` and `waiting_child` are not valid for a running child.
- Shared nested-admission and replay validation now requires the exact latest child checkpoint at the execution's current version, with exactly one row for that version. It checks owner/task/job/execution links, matching job and execution ownership generations, matching task reservation generation, valid phase/cursor/active-step shape, and the task-step digest. Missing, stale, mismatched, duplicated, malformed, or unsafe checkpoints fail closed inside the existing `BEGIN IMMEDIATE` path.
- Regression coverage reproduces the M1.10 missing-checkpoint replay and tests wrong owner/execution/task/job, generation mismatch, stale/duplicate versions, invalid phase, malformed digest, supported live phases, nested admission rejection, queued replay, and state preservation.
- Verification: checkpoint-focused **16 passed**; generation-focused **13 passed**; lifecycle/replay/lineage/migration-focused **66 passed**; delegation + jobs **149 passed**; full backend **236 passed**; desktop **18 passed across 3 files**; TypeScript and production build passed (1,590 modules). `git diff --check` passed.
- No schema or dependency change. Child jobs remain excluded from worker claims. Full details and commands: `docs/audits/P2_2_4_6_M1_11_CHECKPOINT_PROVENANCE_REMEDIATION.md`. M2 was not started; no changes were staged, committed, or pushed.

## P2.2.4.7 M2.1-M2.5 — Delegated execution acceptance

**Status:** M2.1-M2.4 implementation is present. M2.5 hardening and acceptance verification is complete with **GO** for the documented single-process, sequential SQLite scope. This is not a production-readiness claim.

- M2.1 adds an internal owner-scoped child-job claim with token, generation, expiry and SQLite write serialization. M2.2 persists authorization bound to that exact claim and revalidates lineage, Emergency Stop, SecurityAuthority and execution ceilings. Neither operation by itself starts work.
- M2.3 allows only an admitted, claimed and authorized child through a dedicated sequential-worker path. The worker rechecks the job lease, claim, lineage, registry definition, privacy and security state at dispatch boundaries; execution uses the existing AgentOrchestrator, ToolRegistry and append-only checkpoints.
- M2.4 persists a parent-resume intent only after all children succeed and their result manifest is validated. The existing worker resumes the exact yielded root parent once with owner, checkpoint, result digest, generation and authorization checks. Failed, cancelled, expired or uncertain child outcomes do not become successful parent results. Nested recursive child execution remains unavailable.
- M2.5 expanded the end-to-end success test to assert job/task/execution/claim/checkpoint/resume consistency at admission, child completion, resume intent creation and parent completion. A new HTTP regression verifies `/api/v1/jobs` rejects an admitted child without changing protected state. A two-child test confirms the sequential worker completes at most one child per `process_once` turn. Existing failure-path tests cover stale and expired claims, owner isolation, lineage tampering, permission/privacy changes, Emergency Stop, cancellation, duplicate reconciliation, uncertain dispatch, restart recovery and migration compatibility.
- Verification: focused added regressions **3 passed**; complete delegation admission suite **143 passed**; complete backend suite **295 passed** with normal exit code 0; `git diff --check` passed. All databases were disposable. AI routing and tool behavior in lifecycle tests are controlled; no live external side effect was performed.
- There is no public delegation API or desktop delegation UI. The ordinary job API cannot enqueue admitted child tasks. Inference is sequential on one local worker. The default agent still denies delegation and no context grants are enabled.
- Limits: only one local worker process is supported; SQLite does not provide an accepted multi-process deployment guarantee. Cancellation is cooperative, and an already-started OS/provider operation cannot be rolled back. An unresolved `dispatching` checkpoint fails closed rather than replaying. No physical Windows/WebView validation, production load test, live external integration, durable human approval wait, recursive child execution, or parallel inference is claimed.
- Full acceptance report: `docs/audits/P2_2_4_7_M2_5_DELEGATION_HARDENING_ACCEPTANCE.md`.
- No runtime source, schema, migration, dependency, commit, or push was changed for M2.5.

## P2.2.4.7 M3.1 — Deterministic agent specialization and routing

**Status:** Implemented and backend-verified. Planning can route among the controlled generalist, developer, researcher, and desktop definitions. Delegation behavior remains governed by existing explicit registry allowlists and M2 boundaries.

- Added validated specialization metadata (`coding`, `research`, `desktop`) to versioned agent definitions and to their SHA-256 definition fingerprints. Empty metadata is omitted from the legacy fingerprint payload so existing generalist identity remains stable. Added three local-first specialist definitions with narrower tool-category ceilings; none receives a child-agent allowlist.
- Added deterministic task classification and candidate matching. A specialist must independently satisfy task type, required capabilities, current enabled registry version, immutable fingerprint, tool-category permissions, and privacy ceiling. Ambiguous objectives use only the independently checked generalist. Explicit agent requests reject rather than falling back. Decisions persist the resolved type, explanation and rejected candidate reasons with owner-scoped AgentTask records.
- Provider health is not probed during route selection. Existing inference routing remains responsible for failures and enforces `local_only` at the provider boundary. SecurityAuthority, Emergency Stop, ToolRegistry, approval requirements and policy controls remain in their existing paths. No parallel inference, public delegation API, context sharing or unrestricted recursion was added.
- Focused routing/registry/API compatibility tests: **22 passed**. Full backend suite: **302 passed in 130.30s**, exit code 0. `git diff --check` passed. Tests used disposable SQLite and writable pytest cache/temp directories under `%TEMP%`.
- Report: `docs/audits/P2_2_4_7_M3_1_INTELLIGENT_ROUTING.md`.

## P2.2.4.7 M3.2 — Intelligent task decomposition

**Status:** Implemented; focused verification passed, full backend verification pending. Decomposition produces only a proposed plan; it does not admit or execute delegated children.

- Added deterministic complexity signals so ordinary single-intent requests stay on the M3.1 path. Complex requests receive a structured subtask prompt through the existing local-first provider router under the root task's privacy ceiling.
- Validated 2-5 strict task items, unique IDs, bounded descriptions/outputs, known capabilities, safe credential-free text, valid dependency references, no self/duplicate dependencies, and acyclic graphs. Stable topological ordering records one execution order; no parallel execution is represented.
- Each item uses M3.1 routing intersected with the root agent's effective capability, provider and privacy ceilings. Plans persist owner/root identity, stable subtask IDs, exact agent/version/fingerprint, permissions, dependencies, expected outputs, explanation, and a canonical SHA-256 fingerprint with status `proposed`.
- Added additive `AgentTask` decomposition columns defaulting existing records to `not_required`. Definition pins are held in the task transaction; persistence failures roll back pending child-agent pins. No AgentTask children, delegation rows, jobs, executions, new endpoint, or automatic authorization were added.
- Focused decomposition/routing/registry/API tests: **39 passed in 8.89s**. Full backend suite: **319 passed in 120.72s**, exit code 0. `git diff --check` passed. Tests used disposable SQLite and writable pytest cache/temp directories under `%TEMP%`.
- Report: `docs/audits/P2_2_4_7_M3_2_TASK_DECOMPOSITION.md`.

## P2.2.4.7 M3.3 — Controlled plan approval and execution admission

**Status:** Implemented and verified. Approval does not execute a plan or create delegated children.

- Added an owner/root-scoped `AgentPlanApproval` record and append-only `AgentPlanEvent` history. Decisions are bound to the persisted plan's canonical SHA-256 fingerprint and move through proposed, approved, rejected, expired, or revoked. The admission window is one hour.
- Added an authenticated approve/reject/revoke endpoint requiring the exact plan fingerprint. Approval revalidates root and child agent versions/fingerprints, capabilities, tool-category ceilings, provider preference, privacy ceiling, and the sequential dependency snapshot. A changed or stale plan fails closed.
- `JobService` requires a valid approved plan before accepting a separate owner request to run the root task. Approval itself creates no jobs, child tasks, edges, or executions. The fenced worker passes the approved child list to existing M1 `admit_children`, which repeats approval and snapshot validation inside its `BEGIN IMMEDIATE` transaction and binds the plan approval to the persisted delegation request in the same atomic commit.
- The root coordinator can enter this admission path only through a fenced ordinary root job. Synchronous execution of decomposition roots is rejected. Existing M1 admission performs the SecurityAuthority, Emergency Stop, ownership, privacy/permission, queue-capacity, and daily delegation-budget checks. Failed admission rolls back children, jobs, quota, parent yield, checkpoint, and plan-to-request binding.
- The desktop presents the exact proposal, requires a deliberate approve/reject action, and exposes a separate idempotent admission action. An owner-scoped event-history API returns safe audit metadata, not plan content or credentials. Emergency Stop revokes and audits every unadmitted proposed/approved plan; already-admitted plans remain subject to the existing global task/job cancellation path.
- Revocation before admission terminalizes queued root jobs and requests cancellation for running root jobs. Approval expiry blocks new admission. No new public delegation endpoint, worker child-claim path, parent-resumption mechanism, parallel inference, or unrestricted recursion was added.
- Focused approval/decomposition/delegation/API tests: **177 passed in 114.55s**. Full backend suite: **336 passed in 183.59s**, exit code 0, using a writable pytest cache and temporary directory under `%TEMP%`. Desktop tests: **19 passed**; `npm run build` succeeded; `git diff --check` passed.
- Report: `docs/audits/P2_2_4_7_M3_3_PLAN_APPROVAL_ADMISSION.md`.

## P2.2.4.7 M3.4 — Controlled multi-agent execution orchestration

**Status:** Implemented and verified for the existing local, sequential SQLite worker scope. This is not a production-readiness certification.

- Connected admitted M3.3 plans to the existing M2 delegated claim, authorization, lease, checkpoint, execution, and verified parent-resumption lifecycle. Only the earliest dependency-ready child advances; its predecessor must have a verified successful terminal result.
- Added revalidation at child boundaries for owner, approved plan binding, agent registry fingerprints, permissions/privacy, dependencies, Emergency Stop, and SecurityAuthority. Failed, cancelled, stale, or inconsistent work stops queued descendants. No automatic replay is permitted for uncertain external side effects.
- Added idempotent plan reconciliation, safe owner-scoped execution status, and desktop status/progress display. Approval and admission remain explicit separate actions. No new tables, migrations, dependencies, public delegation API, or second execution engine were added.
- Fixed parent yield checkpoint identity to retain the actual step ID rather than its list index; verified parent resumption requires the exact persisted step/result provenance.
- Focused plan/API integration tests: **22 passed in 24.31s**, exit code 0. Full backend suite: **341 passed in 275.67s**, exit code 0, using writable temporary pytest cache, basetemp, and SQLite paths. Desktop tests: **20 passed** across 3 files; `npx tsc --noEmit` and production `npm run build` passed; `git diff --check` passed.
- **Recommendation: GO for M3.4 within the single-process sequential SQLite scope.** Distributed workers, parallel inference, automatic approval, and replay of uncertain side effects are not covered or authorized.
- Report: `docs/audits/P2_2_4_7_M3_4_CONTROLLED_ORCHESTRATION.md`.

## P2.2.4.7 M3.5 — End-to-end orchestration reliability and acceptance

**Status:** Acceptance work completed for the existing M2-M3 lifecycle; this is not production-readiness certification.

- Added an API-to-worker integration regression covering complex-request coordinator routing, proposal-only state, rejection of job admission before approval, explicit approval, separate idempotent root-job admission, two dependency-ordered children, verified parent resumption, completed root result, and owner-scoped status/events.
- Extended the sequential-plan assertion to verify the persisted subtask-completion audit events contain exactly one entry per completed child ordinal.
- Existing lifecycle coverage verifies failure/cancellation/expiry propagation, crash recovery, uncertain external side effects are not replayed, duplicate completion/reconciliation behavior, stale claims/generations, registry and permission/privacy drift, wrong-owner isolation, Emergency Stop, admission rollback, invalid result provenance, and ordinary job API bypass rejection.
- The integration fixture explicitly seeds the required active `agent_delegate` daily policy in its disposable SQLite database. The first run exposed this missing fixture prerequisite; it was not a runtime defect. No production source or schema changes were required.
- Focused lifecycle selection: **171 passed, 120 deselected in 130.95s**, exit code 0. Full backend suite: **342 passed in 221.35s**, exit code 0, with writable temporary pytest cache, basetemp, and SQLite paths. Desktop tests: **20 passed** across 3 files; TypeScript check and production build passed.
- Verification results, concrete findings, and remaining scope limitations are recorded in the [M3.5 end-to-end acceptance report](../audits/P2_2_4_7_M3_5_END_TO_END_ACCEPTANCE.md).
- **Recommendation: GO for M3.5 acceptance within the local, sequential, single-process SQLite architecture.** This is not production-readiness certification; distributed execution, parallel inference, automatic replay of uncertain side effects, and production load-readiness are not claimed.

## M4.1 — Context-aware agent memory

**Status:** Implemented and verified for bounded, owner-authorized local memory retrieval. This is not production-readiness certification.

- Extended the existing SQLite memory model additively with scope, agent/task provenance, expiry, and revocation metadata. Retrieval uses bounded local lexical relevance ranking and returns structured, provenance-bearing context with explanations; it excludes expired, revoked, unauthorized, stale, private-above-ceiling, and credential-shaped memories.
- Integrated retrieval into root and delegated planning, with effective owner/privacy authorization and agent-scope intersection. Persisted task manifests contain metadata and content hashes rather than memory text, and are revalidated before execution. Current task instructions and existing security gates remain authoritative; task outputs are not automatically saved as memories.
- Added owner-authenticated context previews and explicit revocation APIs, plus desktop controls and retrieved-context display. No external vector store, additional dependency, or competing memory database was introduced.
- Focused memory/registry/API tests: **49 passed**; full backend suite: **349 passed in 181.45s**, exit code 0, using writable temporary pytest cache, basetemp, and SQLite paths. Desktop tests: **21 passed across 3 files**; TypeScript check, production build, and `git diff --check` passed.
- **Recommendation: GO for M4.1 within the local SQLite and currently supported authorization/privacy model.** Retrieval is lexical and intentionally bounded; it is not semantic/vector search, production scale certification, or authorization to override current instructions or execution controls.

## M4.2 — Secure cross-agent knowledge sharing

**Status:** Implemented and verified for explicit, owner-scoped planning-context sharing. This is not production-readiness certification.

- Added the additive SQLite `agent_memory_share_grants` table and owner-authenticated create/list/revoke APIs. Each grant binds one agent-scoped memory to one registered recipient and `planning_context` scope, with owner/source/recipient identities, memory content/privacy snapshot, source and recipient registry pins, expiry, and revocation.
- Revalidates grants, memory content and privacy state, owner scope, both agent definitions, credentials, and the task privacy ceiling at retrieval and immediately before provider dispatch. Rejected grants do not yield prompt content; source provenance accompanies shared excerpts as untrusted context. Revoking or deleting a memory revokes existing grants; audit history contains identifiers and metadata only.
- Added desktop grant controls requiring explicit confirmation, with recipient, scope, status, and expiry display. No tool authority, permission widening, recursive delegation, or cross-owner access is granted.
- Focused memory/API/registry/delegation tests: **200 passed in 112.35s**, exit code 0. Full backend suite: **355 passed in 179.09s**, exit code 0, using writable temporary pytest cache, basetemp, and SQLite paths. Desktop tests: **21 passed across 3 files**; TypeScript check, production build, and `git diff --check` passed.
- An initial full-suite run correctly surfaced the schema-inventory test's missing expected new table; the test was updated, and the final full-suite run passed. No runtime defect was found.
- **Recommendation: GO for M4.2 within the existing single-owner, local SQLite architecture.** Grants cover planning context only; already-dispatched provider requests cannot be recalled, browser/WebView behavior was not end-to-end tested, and this is not multi-tenant or production-load certification.

## M4.3 — Adaptive planning and controlled replanning

**Status:** Implemented and verified; **GO** within the existing local SQLite architecture.

- Added owner-scoped revision reservations and lineage records, binding each revision to its parent task/approval/fingerprint, verified result manifest, source objective, and inherited execution deadline.
- Replanning is limited to terminal failed/cancelled admitted plans with current registry and permission snapshots, verified child results, bounded authorized memory context, and SecurityAuthority/Emergency Stop checks. Uncertain outcomes, stale provenance, credential-like output, and elapsed deadlines fail closed.
- A revision is a new proposed `AgentTask`; it creates no children or jobs. Existing explicit approval and separate admission are required. Sequential M2 execution remains the only execution path, and a lineage is capped at three revision attempts.
- The desktop displays the revision reason and each added, removed, modified, and retained task, and offers an explicit proposal action; it does not approve or admit automatically.
- Revalidates SecurityAuthority, memory grants, and source/result lineage after provider generation, clearing the ORM identity map and transaction snapshot before checks. A concurrent Emergency Stop test confirms the generated proposal is not persisted.
- Focused approval/replanning/decomposition tests: **45 passed**, exit code 0. Full backend suite: **362 passed** in 212.18s, exit code 0, with writable temporary pytest cache and SQLite paths. Desktop tests: **22 passed** across 3 files, exit code 0; standalone `npx tsc --noEmit` and production `npm run build` passed (Vite 6.4.6; 1,590 modules). `git diff --check` passed.
- No unresolved test failures. The diff categorization is a deterministic review aid rather than semantic proof; generated proposals still require explicit user approval and separate admission. A provider request already dispatched cannot be recalled, but its result is discarded if persisted security or lineage state changed, and execution side effects are never automatically replayed.

## M4.4 — Intelligent failure recovery

**Status:** Implemented and verified; **GO** within the existing local, sequential SQLite architecture.

- Added owner-scoped persisted recovery assessments and append-only metadata-only recovery events. Assessments classify application, provider, policy, dependency, expiry, cancellation, and uncertain-side-effect failures from verified M2 evidence.
- Recovery proposes only bounded options: the existing M2-safe retry, M3.1 replacement routing, M4.3 corrective/revised plans, or human intervention. It does not create a retry job or execute work, and uncertain external effects require human intervention.
- Material recovery actions require explicit approval and a separate admission action that reuses M4.3. Admission creates only a revised plan proposal; existing M3.3 plan approval and separate admission remain mandatory before M2/M3.4 execution.
- Revalidates the failure fingerprint, source job/execution/checkpoint, plan, agent registry, effective permissions, privacy, retry budget, replan lineage, Emergency Stop, and SecurityAuthority. Duplicate assessment/decision/admission requests are idempotent and SQLite write transactions prevent partial state.
- The desktop exposes analyze, approve/reject, and separate admit controls plus sanitized classification, evidence, available options, replacement candidates, and recovery status. It never admits or executes recovery automatically.
- Verification: focused recovery/integration selection **88 passed**; full backend suite **384 passed** in 231.84s; desktop Vitest **23 passed**; TypeScript check passed; production build passed (1,590 modules); `git diff --check` passed. All test processes exited code 0.
- This remains proposal-only recovery inside one local owner and one sequential SQLite worker. Distributed workers, automatic uncertain-effect replay, live external integrations, and production-load readiness remain unsupported. The full acceptance record is [M4.4 intelligent failure recovery](../audits/P2_2_4_7_M4_4_INTELLIGENT_FAILURE_RECOVERY.md).

## M4.5 — Advanced intelligence end-to-end acceptance

**Status:** Acceptance completed; **GO** for the existing local, sequential SQLite scope. **NO-GO** for a production-readiness claim or distributed/parallel/uncertain-effect replay authorization.

- Verified the combined M2-M4 lifecycle through existing API, worker, memory, share-grant, replanning, recovery, Emergency Stop, owner-isolation, stale-state, and concurrency suites.
- Confirmed complex request routing/decomposition, explicit plan approval, separate admission, sequential child execution, worker replacement, verified parent resumption, and final status consistency.
- Confirmed authorized memory and cross-agent sharing revalidation, revoked/expired access denial, privacy inheritance, credential filtering, and no cross-owner or cross-agent implicit access.
- Confirmed failed-subtask recovery, explicit recovery approval/admission, M4.3 revised-proposal reuse, replanning, loop caps, and no uncertain-side-effect replay.
- Confirmed stale registries, permission/privacy changes, plan/failure/result identities, duplicate/concurrent requests, and Emergency Stop fail closed across the lifecycle.
- No concrete integration security or runtime source defect was reproduced; no unrelated source, schema, migration, dependency, or execution-engine change was required.
- Focused M2-M4 acceptance selection: **47 passed, 54 deselected**, exit code 0. Full backend suite: **384 passed** in 208.51s, exit code 0. Desktop Vitest: **23 passed**, exit code 0. Standalone TypeScript check, production build (1,590 modules), and `git diff --check` passed.
- Remaining gaps are the documented single-owner/single-process SQLite scope, lack of distributed and exactly-once external execution, lexical rather than semantic memory ranking, hermetic/live-provider limits, and no packaged native/WebView hardware acceptance.
- Full evidence: [M4.5 advanced intelligence acceptance](../audits/P2_2_4_7_M4_5_ADVANCED_INTELLIGENCE_ACCEPTANCE.md).
