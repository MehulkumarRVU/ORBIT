from __future__ import annotations

from collections.abc import Generator
from pathlib import Path
import re
from types import SimpleNamespace
from typing import Any
import unicodedata
from unittest.mock import AsyncMock

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session, sessionmaker

from app.core.config import get_settings
from app.core.config import Settings
from app.core.database import create_db_engine, get_db, init_db
from app.intelligence.base import AIProviderError, ProviderResult
from app.intelligence.router import IntelligenceRouter, RoutedResponse
from app.main import app


def _create_approval(
    client: TestClient,
    action_type: str,
    resource_summary: str,
    payload: dict[str, Any],
) -> str:
    created = client.post(
        "/api/v1/security/approvals",
        json={
            "action_type": action_type,
            "resource_summary": resource_summary,
            "payload": payload,
            "requested_by": "forged-requester",
        },
    )
    assert created.status_code == 201
    assert created.json()["requested_by"] == "owner_loopback"
    approval_id = created.json()["id"]
    decided = client.post(f"/api/v1/security/approvals/{approval_id}/approve", json={})
    assert decided.status_code == 200
    return approval_id


def _assert_gated_delete(
    client: TestClient,
    entity_type: str,
    entity_id: str,
    path: str,
) -> None:
    assert client.delete(path).status_code == 403
    approval_id = _create_approval(
        client,
        "permanent_delete",
        f"{entity_type}:{entity_id}",
        {"entity_type": entity_type, "entity_id": entity_id},
    )
    assert client.delete(f"{path}?approval_id={approval_id}").status_code == 200


class StubRouter(IntelligenceRouter):
    async def generate_with_offline_fallback(
        self,
        messages,
        fallback_text: str,
        preference: str = "auto",
        model: str | None = None,
        is_private: bool = False,
    ) -> RoutedResponse:
        return RoutedResponse(
            result=ProviderResult(
                text=fallback_text or "ORBIT test reply verified.",
                provider="ollama_test",
                model="test-model",
                latency_ms=12,
            ),
            fallback_used=False,
        )


class CapturingRouter(StubRouter):
    def __init__(self) -> None:
        self.messages: list[dict[str, str]] = []
        self.last_preference = ""
        self.last_is_private = False

    async def generate_with_offline_fallback(
        self,
        messages,
        fallback_text: str,
        preference: str = "auto",
        model: str | None = None,
        is_private: bool = False,
    ) -> RoutedResponse:
        self.messages = messages
        self.last_preference = preference
        self.last_is_private = is_private
        return await super().generate_with_offline_fallback(
            messages,
            fallback_text=fallback_text,
            preference=preference,
            model=model,
            is_private=is_private,
        )


@pytest.fixture()
def client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Generator[TestClient, None, None]:
    db_file = tmp_path / "orbit_test.db"
    test_engine = create_db_engine(f"sqlite:///{db_file}")
    TestingSession = sessionmaker(bind=test_engine, autoflush=False, autocommit=False, expire_on_commit=False)
    init_db(target_engine=test_engine)

    def override_db() -> Generator[Session, None, None]:
        db = TestingSession()
        try:
            yield db
        finally:
            db.close()

    app.dependency_overrides[get_db] = override_db
    monkeypatch.setattr("app.security.auth.get_settings", lambda: Settings(api_token=""))
    monkeypatch.setattr("app.api.v1.chat.get_router", lambda: StubRouter())
    monkeypatch.setattr("app.api.v1.tools_and_agents.get_router", lambda: StubRouter())
    monkeypatch.setattr("app.api.v1.hubs.get_router", lambda: StubRouter())

    with TestClient(app) as tc:
        yield tc

    app.dependency_overrides.clear()
    test_engine.dispose()


def test_root_and_health(client: TestClient) -> None:
    root = client.get("/")
    assert root.status_code == 200
    assert root.json()["name"] == "ORBIT"

    health = client.get("/api/v1/health")
    assert health.status_code == 200
    body = health.json()
    assert body["database"] == "healthy"
    assert "ffmpeg_available" in body


def test_system_stats(client: TestClient) -> None:
    res = client.get("/api/v1/system/stats")
    assert res.status_code == 200
    data = res.json()
    assert data["ram_total_gb"] > 0
    assert data["cpu_cores"] >= 1


def test_chat_persists_conversations(client: TestClient) -> None:
    r1 = client.post("/api/v1/chat", json={"message": "Hello ORBIT", "language": "en"})
    assert r1.status_code == 200
    conv_id = r1.json()["conversation_id"]

    r2 = client.post("/api/v1/chat", json={"message": "Follow up", "conversation_id": conv_id})
    assert r2.status_code == 200
    assert r2.json()["conversation_id"] == conv_id

    convs = client.get("/api/v1/conversations").json()
    assert len(convs) == 1
    assert convs[0]["message_count"] == 4

    detail = client.get(f"/api/v1/conversations/{conv_id}").json()
    assert len(detail["messages"]) == 4

    assert client.delete(f"/api/v1/conversations/{conv_id}").status_code == 403
    approval_id = _create_approval(
        client,
        "permanent_delete",
        f"conversation:{conv_id}",
        {"entity_type": "conversation", "entity_id": conv_id},
    )
    assert client.delete(f"/api/v1/conversations/{conv_id}?approval_id={approval_id}").status_code == 200


def test_private_provider_failure_is_explicitly_local_and_not_reported_as_model_success(
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    router = IntelligenceRouter(Settings(cloud_provider="openai_compatible", cloud_api_key="test-key"))
    router.local.generate = AsyncMock(side_effect=AIProviderError("local unavailable"))
    router.cloud.generate = AsyncMock(side_effect=AssertionError("private request must not contact cloud"))
    monkeypatch.setattr("app.api.v1.chat.get_router", lambda: router)

    response = client.post(
        "/api/v1/chat",
        json={"message": "Summarize this private note", "is_private": True, "preference": "cloud"},
    )

    assert response.status_code == 200
    body = response.json()
    assert body["provider_used"] == "offline_template"
    assert body["fallback_used"] is True
    assert "No local AI inference provider responded" in body["assistant_message"]["content"]
    assert "cloud provider" not in body["assistant_message"]["content"].lower()
    router.cloud.generate.assert_not_awaited()


def test_chat_auto_language_detection_persists_unicode_and_uses_localized_prompt(
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    router = CapturingRouter()
    monkeypatch.setattr("app.api.v1.chat.get_router", lambda: router)
    decomposed_message = "Cafe\u0301 project — नमस्ते, मुझे आज मदद चाहिए"

    response = client.post(
        "/api/v1/chat",
        json={"message": decomposed_message, "language": "auto", "is_private": True},
    )
    assert response.status_code == 200
    body = response.json()
    assert body["language"] == "hi"
    assert body["user_message"]["content"] == unicodedata.normalize("NFC", decomposed_message)
    assert body["assistant_message"]["content"].startswith("कोई स्थानीय AI inference provider उत्तर नहीं दे रहा")
    assert "Hindi using Devanagari" in router.messages[0]["content"]
    assert router.last_preference == "local"
    assert router.last_is_private is True

    detail = client.get(f"/api/v1/conversations/{body['conversation_id']}").json()
    assert detail["language"] == "hi"
    assert detail["messages"][0]["content"] == body["user_message"]["content"]

    follow_up = client.post(
        "/api/v1/chat",
        json={"message": "तुमि केमन आछो", "conversation_id": body["conversation_id"], "language": "auto"},
    )
    assert follow_up.status_code == 200
    assert follow_up.json()["language"] == "hi"  # unsupported script keeps conversation language


def test_memory_search_normalizes_unicode_and_preserves_hindi_text(client: TestClient) -> None:
    created = client.post(
        "/api/v1/memory",
        json={
            "memory_type": "note",
            "content": "Cafe\u0301 — मेरी पसंदीदा जगह",
            "tags": "व्यक्तिगत",
            "importance": 4,
            "is_private": True,
        },
    )
    assert created.status_code == 201
    assert created.json()["content"] == "Café — मेरी पसंदीदा जगह"
    assert unicodedata.is_normalized("NFC", created.json()["content"])
    found = client.get("/api/v1/memory", params={"q": "Cafe\u0301"})
    assert found.status_code == 200
    assert found.json()[0]["content"] == created.json()["content"]


def test_private_chat_memory_is_explicit_scoped_and_never_retrieved_in_standard_context(
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    router = CapturingRouter()
    monkeypatch.setattr("app.api.v1.chat.get_router", lambda: router)
    saved = client.post(
        "/api/v1/chat",
        json={
            "message": "Please remember that I prefer concise answers.",
            "language": "en",
            "is_private": False,
            "preference": "auto",
        },
    )
    assert saved.status_code == 200
    saved_body = saved.json()
    assert saved_body["is_private"] is False
    assert saved_body["memories_used"] == 0  # newly saved private memory is not echoed into standard context
    memory_rows = client.get("/api/v1/memory").json()
    assert len(memory_rows) == 1
    assert memory_rows[0]["content"] == "I prefer concise answers"
    assert memory_rows[0]["is_private"] is True
    assert memory_rows[0]["source_conversation_id"] == saved_body["conversation_id"]
    assert memory_rows[0]["source_message_id"] == saved_body["user_message"]["id"]

    standard_followup = client.post(
        "/api/v1/chat",
        json={
            "message": "What answer style should I use?",
            "conversation_id": saved_body["conversation_id"],
            "is_private": False,
            "preference": "auto",
        },
    )
    assert standard_followup.status_code == 200
    assert standard_followup.json()["memories_used"] == 0
    assert "I prefer concise answers" not in router.messages[0]["content"]

    private_turn = client.post(
        "/api/v1/chat",
        json={
            "message": "What response style do I prefer?",
            "conversation_id": saved_body["conversation_id"],
            "is_private": True,
            "preference": "cloud",
        },
    )
    assert private_turn.status_code == 200
    assert private_turn.json()["is_private"] is True
    assert private_turn.json()["memories_used"] == 1
    assert router.last_preference == "local"
    assert router.last_is_private is True

    private_explicit = client.post(
        "/api/v1/chat",
        json={
            "message": "Please remember that my name is Riya.",
            "is_private": True,
        },
    )
    assert private_explicit.status_code == 200
    assert private_explicit.json()["is_private"] is True
    assert len(client.get("/api/v1/memory").json()) == 1


def test_memory_crud(client: TestClient) -> None:
    created = client.post(
        "/api/v1/memory",
        json={"memory_type": "preference", "content": "Prefer concise Python code", "tags": "coding", "importance": 5},
    )
    assert created.status_code == 201
    mid = created.json()["id"]

    listed = client.get("/api/v1/memory?q=concise").json()
    assert len(listed) == 1

    patched = client.patch(f"/api/v1/memory/{mid}", json={"importance": 4})
    assert patched.status_code == 200
    assert patched.json()["importance"] == 4

    assert client.delete(f"/api/v1/memory/{mid}").status_code == 403
    approval_id = _create_approval(
        client,
        "permanent_delete",
        f"memory:{mid}",
        {"entity_type": "memory", "entity_id": mid},
    )
    assert client.delete(f"/api/v1/memory/{mid}?approval_id={approval_id}").status_code == 200


def test_tool_security_and_audit(client: TestClient) -> None:
    # Sensitive tool must be blocked without approval
    blocked = client.post(
        "/api/v1/tools/execute",
        json={"tool_name": "launch_app", "arguments": {"app_name": "notepad"}, "approved": False},
    )
    assert blocked.status_code == 200
    assert blocked.json()["execution_status"] == "blocked"
    assert blocked.json()["approval_status"] == "pending"

    # Unknown tool must be denied
    unknown = client.post("/api/v1/tools/execute", json={"tool_name": "rm_rf_everything"})
    assert unknown.json()["execution_status"] == "blocked"
    assert unknown.json()["approval_status"] == "denied"

    # Safe tool succeeds
    safe = client.post("/api/v1/tools/execute", json={"tool_name": "get_time"})
    assert safe.json()["execution_status"] == "success"

    history = client.get("/api/v1/tools/history").json()
    assert len(history) >= 3


def test_agent_plan_approval_and_execute(client: TestClient) -> None:
    planned = client.post("/api/v1/agent/plan", json={"objective": "Open notepad and check system status"})
    assert planned.status_code == 201
    tid = planned.json()["id"]
    assert planned.json()["requires_approval"] is True

    paused = client.post(f"/api/v1/agent/tasks/{tid}/execute")
    assert paused.json()["status"] == "awaiting_approval"

    forged_execute = client.post(f"/api/v1/agent/tasks/{tid}/execute?approved=true")
    assert forged_execute.status_code == 200
    assert forged_execute.json()["status"] == "awaiting_approval"

    bypass = client.post(f"/api/v1/agent/tasks/{tid}/approve")
    assert bypass.status_code == 409
    assert client.get("/api/v1/agent/tasks").json()[0]["requires_approval"] is True


def test_email_freelance_social_video_pairing(client: TestClient) -> None:
    # Email
    draft = client.post(
        "/api/v1/email/generate",
        json={"purpose": "Pitch AI automation service", "to_address": "founder@example.com", "recipient_name": "Aarav"},
    )
    assert draft.status_code == 201
    email = draft.json()
    did = email["id"]
    email_approval = _create_approval(
        client,
        "email_approve",
        f"email:{did}",
        {
            "draft_id": did,
            "to_address": email["to_address"],
            "subject": email["subject"],
            "body": email["body"],
            "from_address": get_settings().smtp_from,
        },
    )
    approved = client.post(f"/api/v1/email/drafts/{did}/approve?approval_id={email_approval}")
    assert approved.status_code == 200
    assert approved.json()["draft"]["status"] == "approved"
    _assert_gated_delete(client, "email_draft", did, f"/api/v1/email/drafts/{did}")

    # Freelance + Income
    lead = client.post(
        "/api/v1/freelance/leads",
        json={"client_name": "Riya", "project_title": "AI Chatbot MVP", "budget_inr": 45000},
    )
    assert lead.status_code == 201
    lid = lead.json()["id"]
    prop = client.post(
        "/api/v1/freelance/proposal",
        json={"lead_id": lid, "client_name": "Riya", "project_title": "AI Chatbot MVP", "budget_inr": 45000},
    )
    assert prop.status_code == 200
    assert "AI Chatbot MVP" in prop.json()["proposal"]
    _assert_gated_delete(client, "freelance_lead", lid, f"/api/v1/freelance/leads/{lid}")

    inc = client.post("/api/v1/freelance/income", json={"source": "Riya", "amount_inr": 20000})
    assert inc.status_code == 201
    income_id = inc.json()["id"]
    _assert_gated_delete(client, "income_entry", income_id, f"/api/v1/freelance/income/{income_id}")

    # Social
    acc = client.post("/api/v1/social/accounts", json={"platform": "linkedin", "handle": "@orbitbuilder"})
    assert acc.status_code == 201
    account_id = acc.json()["id"]
    _assert_gated_delete(client, "social_account", account_id, f"/api/v1/social/accounts/{account_id}")
    post = client.post("/api/v1/social/generate", json={"platform": "linkedin", "topic": "Local-first AI"})
    assert post.status_code == 201
    post_id = post.json()["id"]
    _assert_gated_delete(client, "social_post", post_id, f"/api/v1/social/posts/{post_id}")

    # Video + SRT
    vp = client.post(
        "/api/v1/video/projects",
        json={"title": "ORBIT Launch", "topic": "Personal AI OS", "platform": "youtube_shorts", "duration_seconds": 10},
    )
    assert vp.status_code == 201
    vid = vp.json()["id"]
    scripted = client.post(f"/api/v1/video/projects/{vid}/script")
    assert scripted.status_code == 200
    assert scripted.json()["status"] == "scripted"
    srt = client.get(f"/api/v1/video/projects/{vid}/srt")
    assert srt.status_code == 200
    assert "-->" in srt.text
    _assert_gated_delete(client, "video_project", vid, f"/api/v1/video/projects/{vid}")

    # Pairing
    dev = client.post("/api/v1/pairing/devices", json={"device_name": "Pixel Test"})
    assert dev.status_code == 201
    assert dev.json()["pairing_code"].startswith("ORB-")
    device_id = dev.json()["id"]
    _assert_gated_delete(client, "paired_device", device_id, f"/api/v1/pairing/devices/{device_id}")


def test_email_and_social_approvals_bind_full_payload(client: TestClient) -> None:
    email_response = client.post(
        "/api/v1/email/drafts",
        json={"to_address": "person@example.com", "subject": "Original", "body": "Original body"},
    )
    email = email_response.json()
    email_id = email["id"]
    email_approval = _create_approval(
        client,
        "email_send",
        f"email:{email_id}",
        {
            "draft_id": email_id,
            "to_address": email["to_address"],
            "subject": email["subject"],
            "body": email["body"],
            "from_address": get_settings().smtp_from,
        },
    )
    edited = client.patch(f"/api/v1/email/drafts/{email_id}", json={"body": "Changed after approval"})
    assert edited.status_code == 200
    blocked_send = client.post(
        f"/api/v1/email/drafts/{email_id}/approve?attempt_smtp=true&approval_id={email_approval}"
    )
    assert blocked_send.status_code == 200
    assert blocked_send.json()["draft"]["status"] == "draft"
    assert "payload mismatch" in blocked_send.json()["note"].lower()
    assert client.patch(f"/api/v1/email/drafts/{email_id}", json={"status": "sent"}).status_code == 403

    exact_email_approval = _create_approval(
        client,
        "email_send",
        f"email:{email_id}",
        {
            "draft_id": email_id,
            "to_address": email["to_address"],
            "subject": email["subject"],
            "body": "Changed after approval",
            "from_address": get_settings().smtp_from,
        },
    )
    locally_queued_send = client.post(
        f"/api/v1/email/drafts/{email_id}/approve?attempt_smtp=true&approval_id={exact_email_approval}"
    )
    assert locally_queued_send.status_code == 200
    assert locally_queued_send.json()["draft"]["status"] == "approved"
    assert "Configure SMTP" in locally_queued_send.json()["note"]

    social_response = client.post(
        "/api/v1/social/posts",
        json={"platform": "linkedin", "title": "Original", "content": "Original post"},
    )
    social = social_response.json()
    social_id = social["id"]
    social_approval = _create_approval(
        client,
        "social_publish",
        f"social_post:{social_id}",
        {
            "post_id": social_id,
            "platform": "linkedin",
            "title": "Original",
            "content": "Original post",
            "hashtags": "",
            "scheduled_for": "",
            "status": "published",
        },
    )
    blocked_publish = client.patch(
        f"/api/v1/social/posts/{social_id}?approval_id={social_approval}",
        json={"content": "Tampered post", "status": "published"},
    )
    assert blocked_publish.status_code == 403
    published = client.patch(
        f"/api/v1/social/posts/{social_id}?approval_id={social_approval}",
        json={"status": "published"},
    )
    assert published.status_code == 200
    assert published.json()["status"] == "published"


def test_video_drawtext_uses_utf8_textfiles_without_expansion(
    client: TestClient,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    title = "Orbit %{1+1};drawtext=text=INJECTED: 'हिंदी'"
    project = client.post(
        "/api/v1/video/projects",
        json={"title": title, "duration_seconds": 5},
    ).json()

    import app.modules.video_service as video_service

    renders = tmp_path / "renders"
    local_font = tmp_path / "Nirmala.ttc"
    local_font.write_bytes(b"test-font")
    monkeypatch.setattr(video_service, "get_settings", lambda: Settings(runtime_dir=str(tmp_path)))
    monkeypatch.setattr(video_service, "ffmpeg_available", lambda: True)
    monkeypatch.setattr(video_service, "_windows_font_path", lambda: local_font)
    observed: dict[str, Any] = {}

    def fake_run(command: list[str], **kwargs: Any) -> SimpleNamespace:
        vf = command[command.index("-vf") + 1]
        observed["vf"] = vf
        observed["cwd"] = kwargs["cwd"]
        refs = re.findall(r"textfile='([^']+)'", vf)
        font_refs = re.findall(r"fontfile='([^']+)'", vf)
        observed["font_refs"] = font_refs
        observed["contents"] = [
            (Path(kwargs["cwd"]) / ref).read_text(encoding="utf-8")
            for ref in refs
        ]
        observed["font_contents"] = [
            (Path(kwargs["cwd"]) / ref).read_bytes()
            for ref in font_refs
        ]
        Path(command[-1]).write_bytes(b"mp4")
        return SimpleNamespace(returncode=0, stderr="")

    monkeypatch.setattr(video_service.subprocess, "run", fake_run)
    rendered = client.post(f"/api/v1/video/projects/{project['id']}/render")

    assert rendered.status_code == 200
    assert rendered.json()["status"] == "rendered"
    assert observed["contents"] == ["ORBIT STUDIO", title]
    assert observed["font_contents"] == [b"test-font", b"test-font"]
    assert len(observed["font_refs"]) == 2
    assert observed["vf"].count("expansion=none") == 2
    assert "drawtext=text=" not in observed["vf"]
    assert all(not (Path(observed["cwd"]) / ref).exists() for ref in observed["font_refs"])


def test_video_canvas_fallback_is_not_reported_as_successful_title_render(
    client: TestClient,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    project = client.post(
        "/api/v1/video/projects",
        json={"title": "Fallback status test", "duration_seconds": 5},
    ).json()

    import app.modules.video_service as video_service

    local_font = tmp_path / "Nirmala.ttc"
    local_font.write_bytes(b"test-font")
    monkeypatch.setattr(video_service, "get_settings", lambda: Settings(runtime_dir=str(tmp_path)))
    monkeypatch.setattr(video_service, "ffmpeg_available", lambda: True)
    monkeypatch.setattr(video_service, "_windows_font_path", lambda: local_font)
    calls = 0

    def fake_run(command: list[str], **_kwargs: Any) -> SimpleNamespace:
        nonlocal calls
        calls += 1
        if "-vf" in command:
            return SimpleNamespace(returncode=3221225477, stderr="drawtext process crashed")
        Path(command[-1]).write_bytes(b"canvas")
        return SimpleNamespace(returncode=0, stderr="")

    monkeypatch.setattr(video_service.subprocess, "run", fake_run)
    rendered = client.post(f"/api/v1/video/projects/{project['id']}/render")

    assert rendered.status_code == 200
    assert rendered.json()["status"] == "failed"
    assert "Title render failed" in rendered.json()["render_log"]
    assert "blank canvas fallback" in rendered.json()["render_log"]
    assert rendered.json()["output_path"]
    assert calls == 2


def test_video_render_fails_clearly_when_explicit_font_is_missing(
    client: TestClient,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    project = client.post(
        "/api/v1/video/projects",
        json={"title": "Missing font test", "duration_seconds": 5},
    ).json()

    import app.modules.video_service as video_service

    monkeypatch.setattr(video_service, "get_settings", lambda: Settings(runtime_dir=str(tmp_path)))
    monkeypatch.setattr(video_service, "ffmpeg_available", lambda: True)
    monkeypatch.setattr(video_service, "_windows_font_path", lambda: tmp_path / "missing.ttc")

    def fail_if_called(*_args: Any, **_kwargs: Any) -> SimpleNamespace:
        raise AssertionError("FFmpeg must not run without the configured local font.")

    monkeypatch.setattr(video_service.subprocess, "run", fail_if_called)
    rendered = client.post(f"/api/v1/video/projects/{project['id']}/render")

    assert rendered.status_code == 200
    assert rendered.json()["status"] == "failed"
    assert "Required Windows font was not found" in rendered.json()["render_log"]
    assert rendered.json()["output_path"] == ""


def test_pairing_endpoint_returns_one_time_token_and_verifies_it(client: TestClient) -> None:
    response = client.post("/api/v1/pairing/devices", json={"device_name": "Pixel"})
    assert response.status_code == 201
    device = response.json()
    assert len(device["access_token"]) >= 32

    listed = client.get("/api/v1/pairing/devices").json()
    assert all("access_token" not in row for row in listed)

    valid = client.post("/api/v1/pairing/verify", json={"access_token": device["access_token"]})
    assert valid.status_code == 200
    assert valid.json()["device_id"] == device["id"]

    invalid = client.post("/api/v1/pairing/verify", json={"access_token": "x" * 40})
    assert invalid.status_code == 401

    _assert_gated_delete(
        client,
        "paired_device",
        device["id"],
        f"/api/v1/pairing/devices/{device['id']}",
    )
    revoked = client.post("/api/v1/pairing/verify", json={"access_token": device["access_token"]})
    assert revoked.status_code == 401
