# ORBIT P0 Security Boundary Review

**Scope:** Security boundary review and narrowly scoped remediation, after roadmap approval. This phase did not replace ORBIT's architecture or copy reference-repository code. It is limited to the existing FastAPI, SQLAlchemy, `SecurityAuthority`, agent orchestrator, and Tauri/React client boundaries.

## Outcome

The reviewed authorization design is centrally enforced and fail-closed for unknown actions. No broad rewrite was warranted. The concrete credential-retention gap affected both audit and approval records: audit storage could retain generic API keys, bearer values, or credentials supplied under nested tool argument keys, and approval payloads/decision notes could persist credential material. Audit sanitization now covers those shapes recursively; credential-bearing approval payloads/resources are rejected, and approval decision notes are sanitized before storage.

## Findings by requested boundary

| Boundary | Existing implementation and evidence | P0 disposition |
|---|---|---|
| Tool execution authorization | `backend/app/tools/registry.py` ignores the caller's `approved` boolean, resolves tools from a fixed registry, and calls `SecurityAuthority.authorize` before dispatch. Unknown tool names are authorized as unknown actions, which classify Red and fail closed. Sensitive operations consume a server-side `approval_id` or bounded policy. | Preserved. Regression coverage confirms `?approved=true` does not let an agent execute a Yellow action. No unrestricted shell tool is registered. |
| Agent permission boundaries | `backend/app/agents/orchestrator.py` and `backend/app/api/v1/tools_and_agents.py` constrain model plans to the server tool catalog and route each step through the authority. Model-selected approval claims are not trusted; exact approvals are bound to the step's action/resource/payload. | Preserved. Tests cover plan sanitization and approval bypass attempts. Agent orchestration remains within ORBIT's current modular monolith. |
| Approval request validation | `backend/app/security/authority.py` accepts approval requests only for Yellow actions. `backend/app/security/approvals.py` uses canonical payload hashing, expiry, atomic status consumption, and atomic daily quota increments. Request schemas constrain TTL and daily limits. | Preserved. Exact binding, expiry, replay, concurrency, invalid action, and daily limit tests remain in place. Added an unauthenticated approval-create route regression check. |
| Authentication and ownership | `backend/app/main.py` applies `backend/app/security/auth.py` owner auth middleware to `/api/v1` except `/health` and `/pairing/verify`. Without a configured token, access is loopback-only; configured Bearer/X-Orbit-Token values use constant-time comparison. Pairing verification validates a paired-device token but does not authorize owner API routes. | Preserved and tested over representative protected reads and approval creation; valid owner and invalid paired tokens are checked. This is single-owner authentication, not per-user or tenant ownership. |
| Audit log integrity | `backend/app/models/entities.py` installs SQLite triggers that reject update/delete of `tool_executions`. `backend/app/tools/registry.py` persists audit input/output, and policy decisions route through `SecurityAuthority._audit`. | Preserved. Added generic credential redaction before persistence. Existing trigger tests establish application/database-level append-only behavior. The SQLite file and triggers remain editable by a local OS principal with direct file/database control. |
| Emergency Stop | `backend/app/security/emergency_stop.py` persists global stop state, cancels planned/awaiting/running agent tasks and pending/approved requests, and writes a stop/resume audit entry. `SecurityAuthority.authorize` checks stop before zone/approval logic. | Preserved and regression-tested across tools, chat, planning, pairing, render, restart persistence, and explicit resume. Already-running external side effects may not be interruptible. |
| Daily policy limits | `backend/app/security/approvals.py` atomically increments bounded daily counters and rejects exhausted limits. `SecurityAuthority` only uses policy for Yellow actions and excludes approval/policy-management recursion. | Preserved. Concurrency and boundary tests remain in the backend suite. |
| Windows automation safety | `backend/app/tools/application_launcher.py` uses a small application allowlist, shell-free process launch, and a fixed `ms-settings:` URI. `backend/app/tools/registry.py` constrains file tools to configured roots after path resolution. | Preserved. Added regression coverage that launch arguments resolve to the allowlisted binary, use `shell=False`, and reject injection-like app names. No Code Integrity restrictions were changed or bypassed. |

## Implemented changes

- `backend/app/security/zones.py`: added recursive redaction for credential-named fields, common API key/token formats, bearer strings, and credential assignments. Existing financial credential detection still redacts the complete affected payload.
- `backend/app/security/authority.py`: applies the sanitizer to persisted audit action/resource/payload/reason fields.
- `backend/app/security/approvals.py`: sanitizes owner decision notes before persistence; approval request validation in `SecurityAuthority` rejects credential-bearing resource/payload fields before the request is stored.
- `backend/app/security/emergency_stop.py`: sanitizes persisted stop and resume reason text.
- `backend/tests/test_security_authority.py`: tests route-wide owner authentication, paired-token privilege separation, approval creation authentication, and credential redaction in tool and Emergency Stop audits.
- `backend/tests/test_security_hardening.py`: verifies allowlisted Windows launch behavior and rejection of an injection-like application name.
- `backend/tests/test_api.py`: confirms a query-string `approved=true` cannot bypass agent approval.
- `README.md` and `TECH.md`: describe the actual security model and its limitations.

## Verification

- Backend suite: **27 passed** with `python -m pytest -q -p no:cacheprovider --basetemp=.pytest_p0_run` from `backend/`.
- Desktop tests: **6 passed** with `npm.cmd test` from `apps/desktop/`.
- Standalone TypeScript check: passed with `npx.cmd tsc --noEmit`.
- Production frontend build: passed with `npm.cmd run build` (TypeScript compilation and Vite 6.4.6 production bundle; 1,587 modules transformed).
- Security regression selection: **27 passed** with `python -m pytest -q -p no:cacheprovider --basetemp=.pytest_p0_security_run tests/test_security_authority.py tests/test_security_hardening.py tests/test_api.py`.
- The sandbox initially denied esbuild/Vite access to a parent path while loading the desktop config. The authorized reruns completed successfully; no source/build configuration workaround was made.
- Native Tauri build is not part of this P0 run and remains subject to the previously documented Windows Code Integrity restriction. No bypass was attempted.

## Unresolved risks and limits

1. Emergency Stop blocks new authorization and cancels queued work, but cannot promise to halt an already-started process, network request, render, or other external side effect. A check-to-side-effect race can exist for work already admitted to a service.
2. Owner authentication is one shared local owner token/loopback boundary. There is no multi-user identity, role model, or tenant ownership isolation.
3. `/api/v1/pairing/verify` is intentionally exempt from owner auth so a paired device can verify its token. The returned device identity does not make that token valid for owner routes; a future companion authorization design needs separately scoped permissions and lifecycle controls.
4. Credential detection is defense in depth based on sensitive field names and recognized text formats. Unknown credential formats in innocuously named arbitrary strings may remain; the system should avoid sending secrets as tool arguments in the first place.
5. SQLite append-only triggers prevent ordinary application updates/deletes, but they are not cryptographic tamper evidence and do not stop a local attacker who can modify the database file or schema.
6. Windows native Tauri build and launch remain unverified under the current host policy. This review did not alter Code Integrity settings.

## Remaining work

P0 is complete. Stop here; P1 requires separate user approval before implementation begins.
