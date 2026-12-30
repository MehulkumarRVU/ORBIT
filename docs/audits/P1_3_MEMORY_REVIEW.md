# P1.3 Persistent Memory Intelligence Review

**Status:** Complete; stop after P1.3 pending approval for P1.4.

## Scope and audit findings

The existing architecture was retained: a single-owner FastAPI service, SQLAlchemy, and the existing SQLite `memories` table. Before this phase, memory supported categorized CRUD, expiry, importance, and substring search. The conversation service retrieved a few records with token overlap and importance scoring. It did not extract user-requested memories, record their source, rank by query relevance robustly, or reliably exclude private memories. Conversations did not persist privacy state, so a later turn could expose prior private history to a cloud route.

Relevant existing and changed source files:

| File | Role and P1.3 changes |
|---|---|
| `backend/app/models/entities.py` | Keeps `Memory` and `Conversation`; adds memory key, source conversation/message IDs, update time, unique keyed-memory index, and persisted conversation privacy. |
| `backend/app/core/database.py` | Adds backward-compatible SQLite migrations for those fields and indexes; backfills old memory update times from creation times. |
| `backend/app/schemas/schemas.py` | Defines the allowed memory categories and returns provenance/update/privacy fields in API schemas. |
| `backend/app/memory/service.py` | Normalizes, explicitly extracts, categorizes, deduplicates, corrects, rejects credential-like content, and ranks relevant entries. |
| `backend/app/conversation/service.py` | Extracts only on explicit non-private requests, latches private conversations, forces private turns to local routing, and controls whether private memory can enter context. Frames memory as untrusted context. |
| `backend/app/api/v1/memory.py` | Uses idempotent upsert semantics; returns 201 for a new entry and 200 when an existing entry is merged/corrected. Existing authenticated routing remains in force. |
| `apps/desktop/src/types/orbit.ts`, `services/api.ts`, `pages/MemoryAndAgentsView.tsx` | Carries category/provenance/privacy fields and exposes memory correction in the current memory UI. |
| `apps/desktop/src/pages/CommandView.tsx` | Reflects persisted private conversation state and uses local preference for private turns. |
| `backend/tests/test_memory.py`, `test_api.py`, `test_security_authority.py` | Cover extraction, ranking, duplicate/correction, Unicode, credentials, persistence, privacy, migration, routing, and authenticated access. |

## Implemented behavior

1. **Structured categories:** Requests validate `fact`, `preference`, `project`, `contact`, `goal`, `rule`, or `note`.
2. **Extraction and normalization:** Only direct user text beginning with an explicit remember/save instruction is extracted; content and tags are Unicode NFC. No assistant response, private chat, or implicit summary is extracted. Extraction requires memory to be enabled.
3. **Contextual ranking:** Unexpired eligible memories are tokenized with Unicode-aware matching and ranked by document frequency, overlap, exact phrase bonus, and a small importance tie-breaker. Entries with no matching query tokens are excluded.
4. **Duplicates and corrections:** Exact normalized duplicates in the same category/privacy scope merge tags and preserve the stronger importance. A small stable-key set supports correction of common facts (name, location, timezone, response style, language); keyed updates keep the row ID and refresh provenance/time. Project keys are derived from normalized tokens.
5. **Provenance and timestamps:** Extracted memories record source conversation and message IDs. `updated_at` is set at creation and changes after merge/correction. Manual CRUD remains available through existing routes.
6. **Privacy-aware context:** Extracted conversational memories are private by default. Private entries are only considered for local inference. A private flag latches on the conversation and forces local routing for later turns, so existing private history is not sent to cloud inference. Private conversations never trigger extraction.
7. **Credentials:** Credential-shaped memory content is rejected before persistence. The chat itself continues without storing that candidate.
8. **Prompt boundary:** Retrieved memories are labeled as contextual data that may be stale and cannot override system rules, approvals, or confirmation requirements.

## Retrieval technology decision

SQLite FTS5 was confirmed available in the local SQLite build, but it remains lexical search. Introducing FTS would require keeping an index synchronized with edits, deletion, migration, and Unicode tokenization while not addressing paraphrases. The current service uses dependency-free lexical ranking against the existing bounded SQLite set. It does not introduce PostgreSQL, pgvector, an embedding runtime, or external infrastructure. This preserves local-first behavior and current hardware headroom.

Semantic retrieval remains a measured future option if lexical recall is insufficient. Any future evaluation should compare a representative, privacy-safe query set against the current baseline and account for local model footprint, latency, reindexing, and deletion behavior before adding a dependency.

## Security and compatibility

- Owner authentication middleware continues to guard the memory API. The memory tests confirm unauthenticated writes and corrections are rejected and owner-authenticated operations succeed.
- SQLite changes are additive. The legacy schema migration test verifies old memory and conversation rows remain present and receive the new fields.
- Conversation privacy is persisted and latched. Legacy conversations default to non-private because their historical privacy state was not stored; ORBIT cannot infer whether such old history was private. This is a residual compatibility/privacy limitation.
- Extracted memories are private. Explicit user-authored manual memory can still use the existing privacy field; all API memory operations remain owner-authenticated. The app is a single-owner local database, not a multi-tenant system.
- Memory content is untrusted prompt context. It does not authorize tools or approvals. Credential filtering uses the existing security credential detector; no secrets are intentionally persisted.
- There is no owner ID column because the current database and authentication model are single-owner. Do not interpret authentication as tenant isolation.

## Limitations and unresolved risks

- Retrieval is lexical. A paraphrase without shared terms can be missed; no semantic quality claim is made.
- Explicit-intent parsing, category assignment, and stable-key extraction are heuristic and cover a limited English phrasing set. No Hindi natural-language extraction quality claim is made, even though Hindi Unicode storage/retrieval is tested.
- Stable keys intentionally cover a small set. Contradictions without a matching key may coexist rather than be automatically resolved; this avoids deleting unrelated facts based on uncertain inference.
- Duplicate detection is deterministic within the request path and backed by a unique keyed index. Concurrent conflicting writes can still require API-level retry handling if simultaneous writes become common.
- Existing API credentials and the single-owner model remain the trust boundary; local OS users with direct access to the SQLite file are outside this application-level isolation.
- TTS/ASR language quality is unrelated to memory verification and remains as documented under P1.1/P1.2.

## Verification results

- Backend: `python -m pytest -q -p no:cacheprovider --basetemp=.pytest_p13_full` — **43 passed**.
- Desktop tests: `npm.cmd test -- --run` — **12 passed** across 2 files.
- TypeScript: `npx.cmd tsc --noEmit` — passed.
- Production frontend build: `npm.cmd run build` — passed; Vite 6.4.6 transformed 1,588 modules.
- Desktop test/build first failed inside the sandbox because esbuild could not traverse the workspace parent directory. The same requested verification commands were then run with the approved outside-sandbox execution route and passed. No Code Integrity settings were changed.

Tests include SQLite restart persistence; Hindi Unicode storage and retrieval; duplicate merge and keyed correction; unrelated-query exclusion despite high importance; expired/private filtering behavior; credential rejection; private extraction suppression; authenticated memory API access; private-to-local conversation routing; and additive migration of legacy tables. The backend regression suite and desktop suite passed. Actual Ollama model behavior and long-term retrieval quality on real user data were not measured.

## Recommendations for later phases

| Recommendation | Evidence / current behavior | Adaptation and compatibility | Security, complexity, priority |
|---|---|---|---|
| Evaluate broader correction keys and language-aware explicit intent | `backend/app/memory/service.py` currently uses a small English regex set; P1.2 language routing is in `backend/app/conversation/language.py`. | Add deterministic patterns only with fixture-based tests for supported text languages; keep inference off by default and retain explicit save intent. No dependency required. | Prevent unintended retention; low-to-medium complexity; P2/after observed need. |
| Measure lexical recall before considering semantic search | `MemoryService.retrieve_relevant` uses SQLite-backed lexical scoring; FTS5 is available but remains lexical. | Build a non-sensitive benchmark against current behavior first. Any embedding option must run locally or preserve explicit local-only context constraints. | Model and index can expose private context or increase resource use; medium/high complexity; defer until measured recall failure. |
| Add retry handling for keyed concurrent upserts if concurrency warrants it | Unique index in `entities.py` protects duplicate keys; service performs lookup then insert/update. | Catch only unique-key conflicts, rollback, and re-read the same scoped key; retain SQLite semantics and tests. | Avoid dropping corrections or returning 500 on a race; low complexity; P2/operational evidence first. |

P1.3 is complete. P1.4 has not started.
