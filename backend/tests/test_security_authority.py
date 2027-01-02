from __future__ import annotations

from collections.abc import Generator
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, sessionmaker

from app.core.config import Settings
from app.core.database import Base, create_db_engine, get_db, init_db
from app.intelligence.base import ProviderResult
from app.intelligence.router import IntelligenceRouter, RoutedResponse
from app.main import app
from app.models.entities import ApprovalRequest, ToolExecution
from app.security.approvals import (
    create_approval_request,
    decide_approval,
    try_consume_daily_policy,
    upsert_daily_policy,
    verify_and_consume_approval,
)
from app.security.authority import SecurityAuthority


class StubRouter(IntelligenceRouter):
    async def generate_with_offline_fallback(
        self,
        messages,
        fallback_text: str,
        preference: str = "auto",
        model: str | None = None,
        is_private: bool = False,
        privacy_ceiling: str = "cloud_allowed",
    ) -> RoutedResponse:
        return RoutedResponse(
            result=ProviderResult(
                text=fallback_text or "ok",
                provider="stub",
                model="stub",
                latency_ms=1,
            ),
            fallback_used=False,
        )


@pytest.fixture()
def test_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    db_file = tmp_path / "orbit_sec_test.db"
    db_url = f"sqlite:///{db_file}"
    engine = create_db_engine(db_url)
    SessionMaker = sessionmaker(bind=engine, autoflush=False, autocommit=False, expire_on_commit=False)
    init_db(target_engine=engine)

    def override_db() -> Generator[Session, None, None]:
        db = SessionMaker()
        try:
            yield db
        finally:
            db.close()

    app.dependency_overrides[get_db] = override_db
    app.state.disable_job_worker = True
    monkeypatch.setattr("app.api.v1.chat.get_router", lambda: StubRouter())
    monkeypatch.setattr("app.api.v1.tools_and_agents.get_router", lambda: StubRouter())
    monkeypatch.setattr("app.api.v1.hubs.get_router", lambda: StubRouter())
    monkeypatch.setattr("app.security.auth.get_settings", lambda: Settings(api_token=""))

    with TestClient(app) as tc:
        yield tc, SessionMaker, db_url, engine

    app.dependency_overrides.clear()
    app.state.disable_job_worker = False
    engine.dispose()


def test_emergency_stop_global_and_persists_across_restart(test_env) -> None:
    client, _SessionMaker, db_url, old_engine = test_env

    # Create a queued agent task and a pending approval before stopping
    task = client.post("/api/v1/agent/plan", json={"objective": "Open notepad"}).json()
    assert task["status"] == "awaiting_approval"
    video_project = client.post(
        "/api/v1/video/projects",
        json={"title": "Stopped render", "duration_seconds": 5},
    ).json()

    appr = client.post(
        "/api/v1/security/approvals",
        json={"action_type": "launch_app", "resource_summary": "tool:launch_app", "payload": {"app_name": "notepad"}},
    ).json()
    assert appr["status"] == "pending"

    # Trigger Emergency Stop via chat phrase
    chat_res = client.post("/api/v1/chat", json={"message": "ORBIT, stop all operations."})
    assert chat_res.status_code == 200
    assert chat_res.json()["provider_used"] == "security_authority"
    assert "EMERGENCY STOP ACTIVATED" in chat_res.json()["assistant_message"]["content"]

    # Confirm persisted status & cancellations
    status = client.get("/api/v1/security/status").json()
    assert status["mode"] == "emergency_stopped"
    assert status["pending_approvals"] == 0

    blocked_approval = client.post(
        "/api/v1/security/approvals",
        json={"action_type": "launch_app", "resource_summary": "tool:launch_app", "payload": {"app_name": "notepad"}},
    )
    assert blocked_approval.status_code == 409

    stopped_plan = client.post("/api/v1/agent/plan", json={"objective": "Open calculator"})
    assert stopped_plan.status_code == 201
    assert stopped_plan.json()["status"] == "cancelled"

    render = client.post(f"/api/v1/video/projects/{video_project['id']}/render")
    assert render.status_code == 200
    assert render.json()["status"] == "failed"
    assert "Emergency Stop" in render.json()["render_log"]

    stopped_pairing = client.post(
        "/api/v1/pairing/devices",
        json={"device_name": "Blocked device"},
    )
    assert stopped_pairing.status_code == 403

    stopped_chat = client.post("/api/v1/chat", json={"message": "ordinary request while stopped"})
    assert stopped_chat.status_code == 403

    tasks = client.get("/api/v1/agent/tasks").json()
    assert tasks[0]["status"] == "cancelled"

    # Simulate full backend restart with a brand new SQLAlchemy engine
    old_engine.dispose()
    restarted_engine = create_db_engine(db_url)
    RestartedSession = sessionmaker(bind=restarted_engine, expire_on_commit=False)
    with RestartedSession() as db2:
        decision = SecurityAuthority(db2).authorize("system_status", "tool:system_status", {})
        assert decision.allowed is False
        assert decision.approval_status == "stopped"
    restarted_engine.dispose()

    # Tools & video render must be blocked while stopped
    tool_res = client.post("/api/v1/tools/execute", json={"tool_name": "get_time"}).json()
    assert tool_res["execution_status"] == "blocked"
    assert tool_res["approval_status"] == "stopped"

    # Unauthorized resume (confirm_resume=False) must fail
    bad_resume = client.post("/api/v1/security/resume", json={"confirm_resume": False})
    assert bad_resume.status_code == 400

    # Explicit resume restores normal operations
    good_resume = client.post("/api/v1/security/resume", json={"confirm_resume": True})
    assert good_resume.status_code == 200
    assert good_resume.json()["mode"] == "active"

    ok_tool = client.post("/api/v1/tools/execute", json={"tool_name": "get_time"}).json()
    assert ok_tool["execution_status"] == "success"

    # Historical audit logs must still exist
    history = client.get("/api/v1/tools/history").json()
    assert any(h["tool_name"] == "emergency_stop" for h in history)
    assert any(h["tool_name"] == "emergency_resume" for h in history)


def test_non_lockout_and_optional_token_auth(test_env, monkeypatch: pytest.MonkeyPatch) -> None:
    client, _SM, _url, _eng = test_env

    # Loopback works when ORBIT_API_TOKEN is unset
    assert client.get("/api/v1/security/status").json()["auth_mode"] == "local_loopback"
    stopped = client.post(
        "/api/v1/security/emergency-stop",
        json={"reason": "test", "triggered_by": "forged-actor"},
    )
    assert stopped.status_code == 200
    assert client.get("/api/v1/security/status").json()["triggered_by"] == "owner_loopback"
    assert client.post("/api/v1/security/resume", json={"confirm_resume": True}).status_code == 200

    # When ORBIT_API_TOKEN is configured, missing/wrong token is rejected (401)
    monkeypatch.setattr("app.security.auth.get_settings", lambda: Settings(api_token="super-secret-owner-token"))
    assert (
        client.get(
            "/api/v1/security/status",
            headers={"Authorization": "Bearer super-secret-owner-token"},
        ).json()["auth_mode"]
        == "token_required"
    )
    assert client.get("/api/v1/security/status").status_code == 401
    assert client.get("/api/v1/health").status_code == 200
    assert client.get("/api/v1/tools").status_code == 401
    assert client.get("/api/v1/tools/history").status_code == 401
    protected_read_paths = [
        "/api/v1/conversations",
        "/api/v1/memory",
        "/api/v1/agent/tasks",
        "/api/v1/jobs",
        "/api/v1/email/drafts",
        "/api/v1/freelance/leads",
        "/api/v1/social/accounts",
        "/api/v1/video/projects",
        "/api/v1/pairing/devices",
        "/api/v1/security/approvals",
    ]
    assert all(client.get(path).status_code == 401 for path in protected_read_paths)
    assert client.post(
        "/api/v1/security/approvals",
        json={"action_type": "launch_app", "resource_summary": "tool:launch_app", "payload": {"app_name": "notepad"}},
    ).status_code == 401
    assert client.post(
        "/api/v1/jobs",
        json={"task_id": "00000000-0000-0000-0000-000000000000", "approval_ids": []},
        headers={"Idempotency-Key": "unauthorized-job-0001"},
    ).status_code == 401
    memory_payload = {
        "memory_type": "preference",
        "content": "Prefer local inference for private work",
        "tags": "privacy",
        "importance": 4,
        "is_private": True,
    }
    assert client.post("/api/v1/memory", json=memory_payload).status_code == 401
    owner_memory = client.post(
        "/api/v1/memory",
        json=memory_payload,
        headers={"Authorization": "Bearer super-secret-owner-token"},
    )
    assert owner_memory.status_code == 201
    memory_id = owner_memory.json()["id"]
    assert client.patch(f"/api/v1/memory/{memory_id}", json={"content": "Unauthorized correction"}).status_code == 401
    assert client.patch(
        f"/api/v1/memory/{memory_id}",
        json={"content": "Prefer verified local inference for private work"},
        headers={"Authorization": "Bearer super-secret-owner-token"},
    ).status_code == 200
    assert (
        client.get(
            "/api/v1/tools",
            headers={"X-Orbit-Token": "super-secret-owner-token"},
        ).status_code
        == 200
    )
    assert (
        client.get(
            "/api/v1/tools/history",
            headers={"Authorization": "Bearer super-secret-owner-token"},
        ).status_code
        == 200
    )
    assert all(
        client.get(path, headers={"Authorization": "Bearer super-secret-owner-token"}).status_code == 200
        for path in protected_read_paths
    )
    assert client.post("/api/v1/security/resume", json={"confirm_resume": True}).status_code == 401
    assert (
        client.post(
            "/api/v1/security/resume",
            json={"confirm_resume": True},
            headers={"Authorization": "Bearer wrong-token"},
        ).status_code
        == 401
    )
    assert (
        client.post(
            "/api/v1/security/resume",
            json={"confirm_resume": True},
            headers={"Authorization": "Bearer super-secret-owner-token"},
        ).status_code
        == 200
    )

    pairing = client.post(
        "/api/v1/pairing/devices",
        json={"device_name": "Authenticated test device"},
        headers={"Authorization": "Bearer super-secret-owner-token"},
    )
    assert pairing.status_code == 201
    pairing_token = pairing.json()["access_token"]
    assert client.get(
        "/api/v1/tools",
        headers={"Authorization": f"Bearer {pairing_token}"},
    ).status_code == 401
    verified = client.post(
        "/api/v1/pairing/verify",
        json={"access_token": pairing_token},
    )
    assert verified.status_code == 200
    assert verified.json()["device_id"] == pairing.json()["id"]


def test_audit_records_redact_api_credentials_and_bearer_values(test_env) -> None:
    client, _SM, _url, _eng = test_env
    fake_credential = "sk-orbit-audit-test-0123456789abcdef"

    response = client.post(
        "/api/v1/tools/execute",
        json={
            "tool_name": "get_time",
            "arguments": {
                "api_key": fake_credential,
                "nested": [{"ORBIT_API_TOKEN": fake_credential}],
                "authorization": f"Bearer {fake_credential}",
            },
        },
    )
    assert response.status_code == 200
    assert response.json()["execution_status"] == "success"
    row = client.get("/api/v1/tools/history").json()[0]
    assert fake_credential not in row["input_json"]
    assert "[redacted]" in row["input_json"]

    stopped = client.post(
        "/api/v1/security/emergency-stop",
        json={"reason": f"Credential test: Bearer {fake_credential}"},
    )
    assert stopped.status_code == 200
    status = client.get("/api/v1/security/status").json()
    assert fake_credential not in status["reason"]
    history = client.get("/api/v1/tools/history").json()
    assert all(fake_credential not in item["input_json"] + item["output_json"] for item in history)


def test_approval_records_reject_credentials_and_redact_decision_notes(test_env) -> None:
    client, _SM, _url, _eng = test_env
    credential = "sk-orbit-approval-test-0123456789abcdef"
    rejected = client.post(
        "/api/v1/security/approvals",
        json={
            "action_type": "launch_app",
            "resource_summary": "tool:launch_app",
            "payload": {"app_name": "notepad", "api_key": credential},
        },
    )
    assert rejected.status_code == 403
    assert credential not in rejected.text

    created = client.post(
        "/api/v1/security/approvals",
        json={
            "action_type": "launch_app",
            "resource_summary": "tool:launch_app",
            "payload": {"app_name": "notepad"},
        },
    )
    assert created.status_code == 201
    approved = client.post(
        f"/api/v1/security/approvals/{created.json()['id']}/approve",
        json={"decision_note": f"Reviewed with Bearer {credential}"},
    )
    assert approved.status_code == 200
    assert credential not in approved.json()["decision_note"]
    assert "[redacted]" in approved.json()["decision_note"]


def test_approval_binding_replay_tamper_and_expiry(test_env) -> None:
    client, SessionMaker, _url, _eng = test_env

    # 1. Forged approved=True boolean without approval_id MUST be blocked
    forged = client.post(
        "/api/v1/tools/execute",
        json={"tool_name": "launch_app", "arguments": {"app_name": "notepad"}, "approved": True},
    ).json()
    assert forged["execution_status"] == "blocked"
    assert forged["approval_status"] == "pending"

    # 2. Valid exact-action approval succeeds ONCE and rejects replay
    with SessionMaker() as db:
        req = create_approval_request(
            db,
            action_type="launch_app",
            resource_summary="tool:launch_app",
            payload={"app_name": "notepad"},
        )
        decide_approval(db, req.id, approve=True)

        # Tampered payload MUST fail hash check
        tampered = SecurityAuthority(db).authorize(
            "launch_app",
            resource_summary="tool:launch_app",
            payload={"app_name": "calculator"},
            approval_id=req.id,
        )
        assert tampered.allowed is False
        assert "payload mismatch" in tampered.reason.lower()

        wrong_resource = SecurityAuthority(db).authorize(
            "launch_app",
            resource_summary="tool:another_app",
            payload={"app_name": "notepad"},
            approval_id=req.id,
        )
        assert wrong_resource.allowed is False
        assert "resource mismatch" in wrong_resource.reason.lower()

        wrong_action = SecurityAuthority(db).authorize(
            "email_send",
            resource_summary="tool:launch_app",
            payload={"app_name": "notepad"},
            approval_id=req.id,
        )
        assert wrong_action.allowed is False
        assert "action mismatch" in wrong_action.reason.lower()

        # Exact payload succeeds and consumes approval
        exact = SecurityAuthority(db).authorize(
            "launch_app",
            resource_summary="tool:launch_app",
            payload={"app_name": "notepad"},
            approval_id=req.id,
        )
        assert exact.allowed is True
        assert exact.approval_status == "approved"

        # Replay attack MUST fail
        replay = SecurityAuthority(db).authorize(
            "launch_app",
            resource_summary="tool:launch_app",
            payload={"app_name": "notepad"},
            approval_id=req.id,
        )
        assert replay.allowed is False
        assert "replay" in replay.reason.lower()

        # 3. Expired approval MUST fail
        exp = create_approval_request(
            db,
            action_type="launch_app",
            resource_summary="tool:launch_app",
            payload={"app_name": "notepad"},
        )
        decide_approval(db, exp.id, approve=True)
        row = db.get(ApprovalRequest, exp.id)
        assert row is not None
        row.expires_at = datetime.now(timezone.utc) - timedelta(minutes=5)
        db.commit()

        expired_check = SecurityAuthority(db).authorize(
            "launch_app",
            resource_summary="tool:launch_app",
            payload={"app_name": "notepad"},
            approval_id=exp.id,
        )
        assert expired_check.allowed is False
        assert "expired" in expired_check.reason.lower()


def test_approval_is_consumed_once_under_concurrency(test_env) -> None:
    _client, SessionMaker, _url, _eng = test_env
    with SessionMaker() as db:
        req = create_approval_request(
            db,
            action_type="launch_app",
            resource_summary="tool:launch_app",
            payload={"app_name": "notepad"},
        )
        decide_approval(db, req.id, approve=True)
        approval_id = req.id

    def consume() -> bool:
        with SessionMaker() as db:
            valid, _message = verify_and_consume_approval(
                db,
                approval_id=approval_id,
                action_type="launch_app",
                resource_summary="tool:launch_app",
                payload={"app_name": "notepad"},
            )
            return valid

    with ThreadPoolExecutor(max_workers=8) as pool:
        results = list(pool.map(lambda _index: consume(), range(8)))

    assert results.count(True) == 1
    assert results.count(False) == 7


def test_task_and_step_bound_approval_rejects_reuse(test_env) -> None:
    _client, SessionMaker, _url, _eng = test_env
    task_id = "11111111-1111-4111-8111-111111111111"
    other_task_id = "22222222-2222-4222-8222-222222222222"
    with SessionMaker() as db:
        request = create_approval_request(
            db,
            "launch_app",
            "tool:launch_app",
            {"app_name": "notepad"},
            owner_id="owner",
            agent_task_id=task_id,
            agent_step_id=1,
        )
        decide_approval(db, request.id, approve=True)

    def authorize(context: dict[str, str | int]):
        with SessionMaker() as db:
            return SecurityAuthority(db).authorize(
                "launch_app",
                "tool:launch_app",
                {"app_name": "notepad"},
                approval_id=request.id,
                allow_daily_policy=False,
                approval_context=context,
            )

    assert not authorize({"owner_id": "owner", "agent_task_id": other_task_id, "agent_step_id": 1}).allowed
    assert not authorize({"owner_id": "owner", "agent_task_id": task_id, "agent_step_id": 2}).allowed
    assert not authorize({"owner_id": "other-owner", "agent_task_id": task_id, "agent_step_id": 1}).allowed
    assert authorize({"owner_id": "owner", "agent_task_id": task_id, "agent_step_id": 1}).allowed


def test_red_zone_and_secret_guardrails(test_env) -> None:
    client, _SM, _url, _eng = test_env

    # Cannot request approval or daily policy for Red Zone actions
    bad_appr = client.post(
        "/api/v1/security/approvals",
        json={"action_type": "transfer_money", "payload": {"amount": 5000}},
    )
    assert bad_appr.status_code == 403

    bad_policy = client.put(
        "/api/v1/security/policies/delete_audit_logs",
        json={"max_per_day": 5, "enabled": True},
    )
    assert bad_policy.status_code == 403

    # Secret patterns rejected in Memory Vault and intercepted in chat
    bad_mem = client.post(
        "/api/v1/memory",
        json={"memory_type": "note", "content": "My UPI PIN is 1234"},
    )
    assert bad_mem.status_code == 403

    bad_chat = client.post(
        "/api/v1/chat",
        json={"message": "Remember my OTP is 849201 for login"},
    )
    assert bad_chat.status_code == 403
    assert "Red Zone" in bad_chat.json()["detail"]

    secret_tool = client.post(
        "/api/v1/tools/execute",
        json={"tool_name": "unknown_tool", "arguments": {"note": "OTP is 849201"}},
    )
    assert secret_tool.json()["execution_status"] == "blocked"

    secret_email = client.post(
        "/api/v1/email/drafts",
        json={"to_address": "person@example.com", "body": "OTP is 849201"},
    )
    assert secret_email.status_code == 403
    secret_social = client.post(
        "/api/v1/social/generate",
        json={"topic": "Share OTP is 849201"},
    )
    assert secret_social.status_code == 403
    secret_plan = client.post(
        "/api/v1/agent/plan",
        json={"objective": "Use OTP is 849201 for a login"},
    )
    assert secret_plan.status_code == 201
    assert "849201" not in secret_plan.json()["objective"]

    history = client.get("/api/v1/tools/history").json()
    assert all("849201" not in row["input_json"] + row["output_json"] for row in history)
    assert client.get("/api/v1/conversations").json() == []


def test_daily_policy_limits_and_concurrency(test_env) -> None:
    _client, SessionMaker, _url, _eng = test_env

    with SessionMaker() as db:
        upsert_daily_policy(db, action_type="email_send", max_per_day=3, enabled=True, notes="Test cap")

    def attempt() -> bool:
        with SessionMaker() as thread_db:
            allowed, _msg = try_consume_daily_policy(thread_db, "email_send")
            return allowed

    with ThreadPoolExecutor(max_workers=8) as pool:
        results = list(pool.map(lambda _i: attempt(), range(10)))

    assert results.count(True) == 3
    assert results.count(False) == 7

    # Date rollover resets quota atomically
    with SessionMaker() as db:
        allowed_next_day, _ = try_consume_daily_policy(db, "email_send", quota_date="2099-01-01")
        assert allowed_next_day is True


def test_security_models_preserve_existing_tables(test_env) -> None:
    _client, _SessionMaker, _url, _eng = test_env
    expected_tables = {
        "conversations",
        "messages",
        "memories",
        "agent_memory_share_grants",
        "tool_executions",
        "agent_tasks",
        "agent_executions",
        "agent_execution_checkpoints",
            "agent_delegation_requests",
            "agent_delegations",
            "agent_delegation_job_claims",
        "agent_parent_resumes",
        "agent_definition_versions",
        "email_drafts",
        "freelance_leads",
        "income_entries",
        "social_accounts",
        "social_posts",
        "video_projects",
        "paired_devices",
        "system_control_state",
        "approval_requests",
        "daily_policy_limits",
        "background_jobs",
        "background_job_events",
        "agent_plan_approvals",
        "agent_plan_events",
        "agent_plan_revisions",
        "agent_failure_recoveries",
        "agent_failure_recovery_events",
    }
    assert set(Base.metadata.tables) == expected_tables


def test_tool_execution_audit_log_is_append_only(test_env) -> None:
    _client, SessionMaker, _url, _eng = test_env
    with SessionMaker() as db:
        entry = ToolExecution(
            tool_name="test_audit",
            input_json="{}",
            output_json="{}",
            approval_status="auto",
            execution_status="success",
        )
        db.add(entry)
        db.commit()

        entry.output_json = '{"mutated": true}'
        with pytest.raises(IntegrityError, match="append-only"):
            db.commit()
        db.rollback()

        entry = db.scalar(select(ToolExecution).where(ToolExecution.tool_name == "test_audit"))
        assert entry is not None
        db.delete(entry)
        with pytest.raises(IntegrityError, match="append-only"):
            db.commit()
        db.rollback()
