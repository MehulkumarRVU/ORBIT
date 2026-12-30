# ORBIT — P2.2.4.5.2 Durable Execution Test-Gap Closure

**Review date:** 2026-12-31
**Repository:** `MehulkumarRVU/ORBIT`
**Branch:** `main`
**Implementation base:** `fa9cb5c7f0c85a6b3437094d682fb8da5e5928d7`
**Scope:** close the two Medium test-evidence gaps from P2.2.4.5.1. Runtime implementation was inspected and exercised but not changed. No production database, live external operation, or native Windows capture path was used.

## Final recommendation

**APPROVE** the P2.2.4.5 durable execution foundation for the documented single-process SQLite deployment scope. The P2.2.4.5.1 test conditions M-01 and M-02 are closed by focused disposable-database regression coverage and the complete backend suite.

This is an automated reliability gate, not a production-readiness claim. External side effects already accepted by an OS/provider cannot be rolled back, SQLite does not provide a multi-process worker coordination guarantee here, and physical Windows/Tauri/WebView2 acceptance remains outstanding.

## Worktree and scope

The checkout began clean on `main` at `fa9cb5c7f0c85a6b3437094d682fb8da5e5928d7`, the pushed P2.2.4.5.1 documentation commit. Tests were added only to `backend/tests/test_jobs.py`. Documentation was updated in this report, `docs/development/PROJECT_STATUS.md`, and the prior P2.2.4.5.1 verification report. No production code, schema, migration, dependency, or data files were changed.

## M-01 — Crash-boundary test coverage: closed

New and existing tests now exercise the relevant durable boundaries:

| Boundary | Test evidence | Expected/observed result |
|---|---|---|
| Execution identity plus first ready checkpoint commit | `test_execution_identity_and_ready_checkpoint_rollback_together_on_commit_failure` | Injected SQLite commit error leaves no execution row, task execution ID, or checkpoint; start fails closed. |
| Crash after ready checkpoint and before first step | `test_ready_checkpoint_recovers_same_execution_before_first_dispatch` | Expired job recovers, the next claim resumes the same execution ID at cursor 0 under a higher worker generation. |
| Checkpointed dispatch boundary before an external operation is accepted | `test_dispatch_boundary_crash_before_external_acceptance_is_not_replayed` | The real worker/orchestrator reaches the tool dispatch boundary with a persisted `dispatching` checkpoint; injected interruption is recovered as uncertain, with no second dispatch. |
| Tool operation returns, completion checkpoint does not commit | `test_real_dispatch_then_missing_completion_checkpoint_is_never_replayed` | Mocked dispatch occurs once; interruption before `step_completed` leaves an uncertain dispatch checkpoint; recovery fails closed and does not dispatch again. |
| Crash after a committed step checkpoint | Existing `test_real_worker_resumes_same_execution_after_committed_step_checkpoint` | A restarted worker resumes the stable execution identity at the next step and completes without replaying the committed step. |
| Terminal checkpoint transaction fails | `test_terminal_checkpoint_commit_failure_recovers_without_false_success` | Injected SQLite failure at checkpoint insert rolls back the terminal transaction. Recovery resumes from the committed final-step cursor, completes the same execution, and does not dispatch the tool twice. |
| Persisted uncertain dispatch recovery | Existing `test_agent_dispatching_checkpoint_is_not_automatically_replayed` | Recovery rejects a `dispatching` latest checkpoint instead of scheduling it for replay. |

The failure injections use SQLite test databases and mocked `ToolRegistry._dispatch`; no actual consequential side effect was sent. This demonstrates ORBIT’s persisted recovery decision and state consistency, not rollback of an external action.

## M-02 — Checkpoint integrity and task mutation: closed

New tests exercise:

- `test_recovery_fails_closed_on_corrupt_checkpoint_metadata[ digest ]`: a later checkpoint with a mismatched SHA-256 digest is not eligible for recovery.
- `test_recovery_fails_closed_on_corrupt_checkpoint_metadata[ phase ]`: an unknown checkpoint phase is not eligible for recovery.
- `test_recovery_fails_closed_on_corrupt_checkpoint_metadata[ task_steps ]`: mutation of persisted task steps after checkpoint creation invalidates the saved digest and fails closed.
- `test_invalid_checkpoint_cursor_fails_before_any_resume_dispatch`: an out-of-range cursor can pass initial safe-phase selection but fails during actual resume before tool dispatch; the job reaches failed state.
- `test_checkpoint_versions_reject_stale_append_and_foreign_keys_are_valid`: stale expected-version append is rejected; duplicate `(execution_id, version)` insertion violates the unique index; `PRAGMA foreign_key_check` returns no violations.
- Existing `test_checkpoint_versions_are_append_only_and_ordered`: versions advance through the supported append path and update attempts are rejected by the SQLite trigger.

The digest comparison is not a cryptographic defense against an attacker with direct write access to the SQLite file and the ability to alter both checkpoint and execution metadata or drop triggers. Local OS/database-file control remains outside this application-level boundary.

## Actual verification commands and results

Commands ran from `backend/` or `apps/desktop/` as stated.

| Command | Result |
|---|---|
| `python -m pytest -p no:cacheprovider --basetemp=.pytest-p2-2-4-5-2-focused5 -q tests/test_jobs.py -k "execution_identity_and_ready or real_dispatch_then or dispatch_boundary_crash or terminal_checkpoint_commit_failure or corrupt_checkpoint or invalid_checkpoint_cursor or checkpoint_versions_reject or ready_checkpoint_recovers"` (backend) | **10 passed, 55 deselected in 5.79s**. |
| `python -m pytest -p no:cacheprovider --basetemp=.pytest-p2-2-4-5-2-final2 -q` (backend) | **152 passed in 63.83s**. |
| `npm.cmd test` (desktop) | **3 test files passed; 18 tests passed**. |
| `npm.cmd run build` (desktop) | **Passed**: `tsc` and Vite production build; 1,590 modules transformed. |
| `git diff --check` | Passed. |

Pytest’s host default temp directory was not used because Windows access to it is denied. Test temporary directories were created under `backend/` and removed after verification. Desktop commands ran with workspace access for esbuild. PowerShell’s `npm.ps1` was not used; no execution policy or Code Integrity settings were changed.

## Security and recovery assessment

- Job lease and AgentTask reservation renewal remain one short SQLite write transaction. Existing paired-update success/failure and rollback tests remain in the full suite.
- `AgentExecution.id` remains stable across safe recovery; worker generation changes do not create a new logical execution.
- Checkpoint updates remain compare-and-set fenced and append-only. Stale checkpoint versions, corrupted checkpoint state, changed task JSON, malformed phases, and invalid cursors do not produce an unsafe resume dispatch in the tested cases.
- Tool dispatch continues through ToolRegistry, SecurityAuthority, Emergency Stop, approval binding, DailyPolicyLimit and the execution fence.
- No delegation, parallel inference, new provider, external infrastructure, or dependency was introduced.

## Remaining limitations

1. When a side effect may have started but its `step_completed` checkpoint is absent, recovery fails closed. The operation could have succeeded, so no automatic exactly-once guarantee is claimed.
2. A narrow check-to-call race remains after the final ownership/security check and before an OS/provider accepts an operation.
3. SQLite locking and these tests cover the current single-process worker scope, not distributed or multi-process ownership.
4. Physical Windows/Tauri/WebView2 execution, live cloud/provider calls, and production database recovery were not exercised.

No P2.2.4.6 or child-agent delegation was started.
