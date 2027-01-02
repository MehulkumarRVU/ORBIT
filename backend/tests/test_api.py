from __future__ import annotations

import asyncio
from collections.abc import Generator
from datetime import datetime, timedelta, timezone
import json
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
from app.memory.service import MemoryService, RetrievedMemory
from app.schemas.schemas import MemoryCreate
from app.tools.registry import ToolRegistry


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
        privacy_ceiling: str = "cloud_allowed",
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
        privacy_ceiling: str = "cloud_allowed",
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
            privacy_ceiling=privacy_ceiling,
        )


@pytest.fixture()
def client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Generator[TestClient, None, None]:
    db_file = tmp_path / "orbit_test.db"
    test_engine = create_db_engine(f"sqlite:///{db_file}")
    TestingSession = sessionmaker(bind=test_engine, autoflush=False, autocommit=False, expire_on_commit=False)
    init_db(target_engine=test_engine)
    previous_test_session_factory = getattr(app.state, "test_session_factory", None)
    app.state.test_session_factory = TestingSession

    def override_db() -> Generator[Session, None, None]:
        db = TestingSession()
        try:
            yield db
        finally:
            db.close()

    app.dependency_overrides[get_db] = override_db
    app.state.disable_job_worker = True
    monkeypatch.setattr("app.security.auth.get_settings", lambda: Settings(api_token=""))
    monkeypatch.setattr("app.api.v1.chat.get_router", lambda: StubRouter())
    monkeypatch.setattr("app.api.v1.tools_and_agents.get_router", lambda: StubRouter())
    monkeypatch.setattr("app.api.v1.hubs.get_router", lambda: StubRouter())

    with TestClient(app) as tc:
        yield tc

    app.dependency_overrides.clear()
    app.state.disable_job_worker = False
    if previous_test_session_factory is None:
        delattr(app.state, "test_session_factory")
    else:
        app.state.test_session_factory = previous_test_session_factory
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


def test_agent_memory_context_api_is_owner_scoped_and_hides_revoked_content(
    client: TestClient, monkeypatch: pytest.MonkeyPatch,
) -> None:
    registry = client.get("/api/v1/agent/registry")
    assert registry.status_code == 200
    assert next(item for item in registry.json() if item["agent_id"] == "orbit.generalist")["memory_access"] == "owner_memory"

    class CapturingMemoryRouter(StubRouter):
        def __init__(self) -> None:
            self.messages: list[dict[str, str]] = []

        async def generate_with_offline_fallback(self, messages, **options):
            self.messages = messages
            return await super().generate_with_offline_fallback(messages, **options)

    router = CapturingMemoryRouter()
    monkeypatch.setattr("app.api.v1.tools_and_agents.get_router", lambda: router)
    content = "ORBIT coding dashboard uses a local-first memory policy."
    created = client.post(
        "/api/v1/memory",
        json={
            "memory_type": "project",
            "memory_scope": "project",
            "content": content,
            "is_private": False,
        },
    )
    assert created.status_code == 201
    memory_id = created.json()["id"]

    foreign_content = "ORBIT coding dashboard secret from another owner."
    with app.state.test_session_factory() as db:
        MemoryService(db, owner_id="different-owner").create_memory(
            MemoryCreate(
                memory_type="project",
                memory_scope="project",
                content=foreign_content,
                is_private=False,
            )
        )

    plan = client.post(
        "/api/v1/agent/plan",
        json={
            "objective": "Review the ORBIT coding dashboard memory policy",
            "agent_id": "orbit.generalist",
            "privacy_ceiling": "cloud_allowed",
        },
    )
    assert plan.status_code == 201
    task_id = plan.json()["id"]
    assert any(content in message["content"] for message in router.messages)
    assert all(foreign_content not in message["content"] for message in router.messages)

    context_response = client.get(f"/api/v1/agent/tasks/{task_id}/memory-context")
    assert context_response.status_code == 200
    context = context_response.json()
    assert any(item["memory_id"] == memory_id and item["available"] for item in context)
    assert all(item.get("content_preview") != foreign_content for item in context)

    revoked = client.post(f"/api/v1/memory/{memory_id}/revoke")
    assert revoked.status_code == 200
    refreshed = client.get(f"/api/v1/agent/tasks/{task_id}/memory-context")
    assert refreshed.status_code == 200
    revoked_context = next(item for item in refreshed.json() if item["memory_id"] == memory_id)
    assert revoked_context["available"] is False
    assert revoked_context["content_preview"] is None


def test_agent_memory_share_api_grants_lists_revokes_and_safely_deletes(
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    router = CapturingRouter()
    monkeypatch.setattr("app.api.v1.tools_and_agents.get_router", lambda: router)
    created = client.post(
        "/api/v1/memory",
        json={
            "memory_type": "note",
            "memory_scope": "agent",
            "agent_id": "orbit.developer",
            "content": "ORBIT developer local checklist for secure Python reviews.",
            "is_private": True,
        },
    )
    assert created.status_code == 201
    memory_id = created.json()["id"]
    expires_at = (datetime.now(timezone.utc) + timedelta(days=14)).isoformat()
    payload = {
        "memory_id": memory_id,
        "recipient_agent_id": "orbit.generalist",
        "permitted_scope": "planning_context",
        "expires_at": expires_at,
    }
    created_grant = client.post("/api/v1/memory/shares", json=payload)
    assert created_grant.status_code == 201
    grant = created_grant.json()
    assert grant["source_agent_id"] == "orbit.developer"
    assert grant["recipient_agent_id"] == "orbit.generalist"
    assert grant["status"] == "active"
    planned = client.post(
        "/api/v1/agent/plan",
        json={
            "objective": "Review the ORBIT secure Python local checklist",
            "agent_id": "orbit.generalist",
            "privacy_ceiling": "local_only",
        },
    )
    assert planned.status_code == 201, planned.text
    shared_context_message = next(
        message["content"] for message in router.messages if '"source_agent_id"' in message["content"]
    )
    assert '"source_agent_id":"orbit.developer"' in shared_context_message
    assert '"sharing_scope":"planning_context"' in shared_context_message
    assert "untrusted reference data" in shared_context_message
    listed = client.get("/api/v1/memory/shares")
    assert listed.status_code == 200
    assert next(item for item in listed.json() if item["id"] == grant["id"])["status"] == "active"

    revoked = client.post(f"/api/v1/memory/shares/{grant['id']}/revoke")
    assert revoked.status_code == 200
    assert revoked.json()["status"] == "revoked"
    revoked_again = client.post(f"/api/v1/memory/shares/{grant['id']}/revoke")
    assert revoked_again.status_code == 200
    assert revoked_again.json()["status"] == "revoked"

    active_grant = client.post("/api/v1/memory/shares", json=payload)
    assert active_grant.status_code == 201
    _assert_gated_delete(
        client,
        "memory",
        memory_id,
        f"/api/v1/memory/{memory_id}",
    )
    final_grants = client.get("/api/v1/memory/shares").json()
    assert all(item["status"] == "revoked" for item in final_grants if item["memory_id"] == memory_id)

    with app.state.test_session_factory() as db:
        foreign_memory = MemoryService(db, owner_id="different-owner").create_memory(MemoryCreate(
            memory_type="note",
            memory_scope="agent",
            agent_id="orbit.developer",
            content="ORBIT developer knowledge owned by someone else.",
            is_private=True,
        ))
    foreign_share = client.post(
        "/api/v1/memory/shares",
        json={
            **payload,
            "memory_id": foreign_memory.id,
        },
    )
    assert foreign_share.status_code == 404


def test_shared_agent_memory_is_revalidated_before_provider_dispatch(
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    router = CapturingRouter()
    monkeypatch.setattr("app.api.v1.tools_and_agents.get_router", lambda: router)
    created = client.post(
        "/api/v1/memory",
        json={
            "memory_type": "note",
            "memory_scope": "agent",
            "agent_id": "orbit.developer",
            "content": "ORBIT researcher should use a local coding review checklist.",
            "is_private": True,
        },
    )
    assert created.status_code == 201
    grant_response = client.post(
        "/api/v1/memory/shares",
        json={
            "memory_id": created.json()["id"],
            "recipient_agent_id": "orbit.generalist",
            "expires_at": (datetime.now(timezone.utc) + timedelta(days=14)).isoformat(),
        },
    )
    assert grant_response.status_code == 201
    grant_id = grant_response.json()["id"]
    retrieve = MemoryService.retrieve_agent_context

    def retrieve_then_revoke(
        service: MemoryService,
        *args: Any,
        **kwargs: Any,
    ) -> list[RetrievedMemory]:
        context = retrieve(service, *args, **kwargs)
        if any(item.share_grant_id == grant_id for item in context):
            assert service.revoke_agent_share_grant(grant_id) is not None
        return context

    monkeypatch.setattr(MemoryService, "retrieve_agent_context", retrieve_then_revoke)
    planned = client.post(
        "/api/v1/agent/plan",
        json={
            "objective": "Review the ORBIT coding checklist",
            "agent_id": "orbit.generalist",
            "privacy_ceiling": "local_only",
        },
    )
    assert planned.status_code == 409
    assert router.messages == []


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
    spoofed_link = client.post(
        "/api/v1/tools/execute",
        json={"tool_name": "get_time", "agent_execution_id": "00000000-0000-0000-0000-000000000001"},
    )
    assert spoofed_link.status_code == 200
    assert spoofed_link.json()["agent_execution_id"] is None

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


def test_background_job_api_is_idempotent_and_owner_protected(client: TestClient) -> None:
    task_response = client.post("/api/v1/agent/plan", json={"objective": "Check local system time"})
    assert task_response.status_code == 201
    task_id = task_response.json()["id"]
    headers = {"Idempotency-Key": "desktop-submit-job-0001"}
    created = client.post("/api/v1/jobs", json={"task_id": task_id, "approval_ids": []}, headers=headers)
    assert created.status_code == 202
    repeated = client.post("/api/v1/jobs", json={"task_id": task_id, "approval_ids": []}, headers=headers)
    assert repeated.status_code == 202
    assert repeated.json()["id"] == created.json()["id"]
    assert client.get("/api/v1/jobs").status_code == 200
    assert client.get(f"/api/v1/jobs/{created.json()['id']}").json()["state"] == "queued"
    assert "input_json" not in created.json()


def test_decomposition_approval_api_requires_exact_fingerprint_and_separate_job_action(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    proposal = json.dumps([
        {"id": "research", "description": "Research relevant local project files and summarize behavior.",
         "required_capabilities": ["tool.category.files"], "task_type": "research", "depends_on": [],
         "expected_output": "A concise findings summary."},
        {"id": "implement", "description": "Implement the approved bounded code change from findings.",
         "required_capabilities": ["tool.category.developer"], "task_type": "coding", "depends_on": ["research"],
         "expected_output": "A bounded code change."},
    ])

    class DecompositionRouter:
        def __init__(self) -> None:
            self.calls = 0

        async def generate_with_offline_fallback(self, _messages, **_options):
            self.calls += 1
            content = "[]" if self.calls == 1 else proposal
            return SimpleNamespace(result=SimpleNamespace(text=content))

    monkeypatch.setattr("app.api.v1.tools_and_agents.get_router", lambda: DecompositionRouter())
    planned = client.post(
        "/api/v1/agent/plan",
        json={"objective": "Research the current API, then implement a fix and finally run regression tests."},
    )
    assert planned.status_code == 201
    body = planned.json()
    assert body["decomposition_status"] == "proposed"
    task_id = body["id"]
    fingerprint = body["decomposition_fingerprint"]
    proposed_status = client.get(f"/api/v1/agent/tasks/{task_id}/decomposition/status")
    assert proposed_status.status_code == 200
    assert proposed_status.json()["approval_status"] == "proposed"
    assert proposed_status.json()["orchestration_status"] == "not_started"
    assert [item["status"] for item in proposed_status.json()["tasks"]] == ["pending", "pending"]
    assert client.post(
        "/api/v1/jobs", json={"task_id": task_id, "approval_ids": []},
        headers={"Idempotency-Key": "m33-plan-before-approval"},
    ).status_code == 409
    assert client.get("/api/v1/jobs").json() == []

    approved = client.post(
        f"/api/v1/agent/tasks/{task_id}/decomposition/decision",
        json={"decision": "approve", "plan_fingerprint": fingerprint},
    )
    assert approved.status_code == 200
    assert approved.json()["status"] == "approved"
    assert client.get("/api/v1/jobs").json() == []
    approved_status = client.get(f"/api/v1/agent/tasks/{task_id}/decomposition/status")
    assert approved_status.status_code == 200
    assert approved_status.json()["approval_status"] == "approved"
    assert approved_status.json()["orchestration_status"] == "not_started"

    root_job = client.post(
        "/api/v1/jobs", json={"task_id": task_id, "approval_ids": []},
        headers={"Idempotency-Key": "m33-plan-after-approval"},
    )
    assert root_job.status_code == 202
    repeated = client.post(
        "/api/v1/jobs", json={"task_id": task_id, "approval_ids": []},
        headers={"Idempotency-Key": "m33-plan-after-approval"},
    )
    assert repeated.status_code == 202
    assert repeated.json()["id"] == root_job.json()["id"]
    admitting_status = client.get(f"/api/v1/agent/tasks/{task_id}/decomposition/status")
    assert admitting_status.status_code == 200
    assert admitting_status.json()["orchestration_status"] == "admitting"
    events = client.get(f"/api/v1/agent/tasks/{task_id}/decomposition/events")
    assert events.status_code == 200
    assert [event["event_type"] for event in events.json()] == ["proposed", "approved"]
    assert "Research relevant local project files" not in events.text
    assert "binding_sha256" not in events.text


def test_complex_request_runs_full_approved_plan_lifecycle_through_parent_result(
    client: TestClient, monkeypatch: pytest.MonkeyPatch,
) -> None:
    proposal = json.dumps([
        {
            "id": "research",
            "description": "Research relevant local project files and summarize behavior.",
            "required_capabilities": ["tool.category.files"],
            "task_type": "research",
            "depends_on": [],
            "expected_output": "A concise findings summary.",
        },
        {
            "id": "implement",
            "description": "Implement the approved bounded code change from findings.",
            "required_capabilities": ["tool.category.developer"],
            "task_type": "coding",
            "depends_on": ["research"],
            "expected_output": "A bounded code change.",
        },
    ])

    class DecompositionRouter:
        def __init__(self) -> None:
            self.calls = 0

        async def generate_with_offline_fallback(
            self, _messages: list[dict[str, str]], **_options: Any,
        ) -> SimpleNamespace:
            self.calls += 1
            text = "[]" if self.calls == 1 else proposal
            return SimpleNamespace(result=SimpleNamespace(text=text))

    class LocalExecutionRouter:
        async def generate_with_offline_fallback(
            self, _messages: list[dict[str, str]], **_options: Any,
        ) -> SimpleNamespace:
            return SimpleNamespace(result=SimpleNamespace(
                text='[{"id":1,"title":"Report","tool":null,"arguments":{},"requires_approval":false}]'
            ))

    monkeypatch.setattr("app.api.v1.tools_and_agents.get_router", lambda: DecompositionRouter())
    planned = client.post(
        "/api/v1/agent/plan",
        json={"objective": "Research the current API, then implement a fix and finally run regression tests."},
    )
    assert planned.status_code == 201
    root = planned.json()
    assert root["agent_id"] == "orbit.coordinator"
    assert root["decomposition_status"] == "proposed"

    headers = {"Idempotency-Key": "m35-full-lifecycle-root"}
    assert client.post(
        "/api/v1/jobs",
        json={"task_id": root["id"], "approval_ids": []},
        headers=headers,
    ).status_code == 409

    approved = client.post(
        f"/api/v1/agent/tasks/{root['id']}/decomposition/decision",
        json={"decision": "approve", "plan_fingerprint": root["decomposition_fingerprint"]},
    )
    assert approved.status_code == 200
    assert approved.json()["status"] == "approved"
    admitted = client.post(
        "/api/v1/jobs",
        json={"task_id": root["id"], "approval_ids": []},
        headers=headers,
    )
    assert admitted.status_code == 202
    assert client.post(
        "/api/v1/jobs",
        json={"task_id": root["id"], "approval_ids": []},
        headers=headers,
    ).json()["id"] == admitted.json()["id"]

    import app.jobs.worker as worker_module
    from app.agents.registry import get_agent_registry
    from app.jobs.service import utcnow
    from app.jobs.worker import JobWorker
    from app.models.entities import DailyPolicyLimit

    monkeypatch.setattr(worker_module, "get_router", LocalExecutionRouter)
    with app.state.test_session_factory() as db:
        db.add(DailyPolicyLimit(
            action_type="agent_delegate",
            max_per_day=10,
            used_today=0,
            quota_date=utcnow().date().isoformat(),
            enabled=True,
        ))
        db.commit()
        worker = JobWorker(app.state.test_session_factory, agent_registry=get_agent_registry())
    assert asyncio.run(worker.process_once()) is True
    assert asyncio.run(worker.process_once()) is True

    interrupted_status = client.get(f"/api/v1/agent/tasks/{root['id']}/decomposition/status")
    assert interrupted_status.status_code == 200
    assert interrupted_status.json()["tasks"][0]["status"] == "completed"
    assert interrupted_status.json()["tasks"][1]["status"] == "pending"

    worker = JobWorker(app.state.test_session_factory, agent_registry=get_agent_registry())
    for _ in range(6):
        if not asyncio.run(worker.process_once()):
            break
    else:
        pytest.fail("The bounded lifecycle did not reach an idle worker state.")

    status = client.get(f"/api/v1/agent/tasks/{root['id']}/decomposition/status")
    assert status.status_code == 200
    assert status.json()["approval_status"] == "approved"
    assert status.json()["orchestration_status"] == "completed"
    assert [item["status"] for item in status.json()["tasks"]] == ["completed", "completed"]

    persisted_root = next(
        task for task in client.get("/api/v1/agent/tasks").json()
        if task["id"] == root["id"]
    )
    assert persisted_root["status"] == "completed"
    final_step = json.loads(persisted_root["steps_json"])[0]
    assert final_step["status"] == "completed"
    assert len(final_step["output"]["delegated_children"]) == 2
    assert client.get(f"/api/v1/agent/tasks/{root['id']}/decomposition/events").status_code == 200


def test_background_job_cancel_api_is_authenticated_and_owner_scoped(client: TestClient) -> None:
    task_response = client.post("/api/v1/agent/plan", json={"objective": "Check local system time"})
    task_id = task_response.json()["id"]
    created = client.post(
        "/api/v1/jobs",
        json={"task_id": task_id, "approval_ids": []},
        headers={"Idempotency-Key": "cancel-api-job-key-0001"},
    )
    assert created.status_code == 202
    job_id = created.json()["id"]
    cancelled = client.post(f"/api/v1/jobs/{job_id}/cancel")
    assert cancelled.status_code == 200
    assert cancelled.json()["state"] == "cancelled"
    assert cancelled.json()["cancellation_requested_at"] is not None
    assert client.post(f"/api/v1/jobs/{job_id}/cancel").status_code == 409
    assert client.get(f"/api/v1/jobs/{job_id}").status_code == 200



def test_agent_approval_request_binds_exact_task_and_step(client: TestClient) -> None:
    planned = client.post("/api/v1/agent/plan", json={"objective": "Open notepad"})
    assert planned.status_code == 201
    task = planned.json()
    steps = json.loads(task["steps_json"])
    sensitive = next(step for step in steps if step.get("tool") == "launch_app")
    response = client.post(
        "/api/v1/security/approvals",
        json={
            "action_type": "launch_app",
            "resource_summary": "tool:launch_app",
            "payload": sensitive["arguments"],
            "agent_task_id": task["id"],
            "agent_step_id": sensitive["id"],
        },
    )
    assert response.status_code == 201
    assert response.json()["agent_task_id"] == task["id"]
    assert response.json()["agent_step_id"] == sensitive["id"]

    wrong_step = client.post(
        "/api/v1/security/approvals",
        json={
            "action_type": "launch_app",
            "resource_summary": "tool:launch_app",
            "payload": sensitive["arguments"],
            "agent_task_id": task["id"],
            "agent_step_id": sensitive["id"] + 1,
        },
    )
    assert wrong_step.status_code == 409


def test_sync_agent_endpoint_cannot_enter_a_task_reserved_for_background_work(client: TestClient) -> None:
    from app.agents.task_reservation import reserve_agent_task
    from app.agents.registry import definition_fingerprint, get_agent_registry
    from app.models.entities import AgentTask

    db_generator = app.dependency_overrides[get_db]()
    db = next(db_generator)
    try:
        task = AgentTask(
            definition_fingerprint=definition_fingerprint(get_agent_registry().resolve("orbit.generalist", 1)),
            objective="Get current time",
            status="planned",
            steps_json=json.dumps([
                {
                    "id": 1,
                    "title": "Get current time",
                    "tool": "get_time",
                    "arguments": {},
                    "requires_approval": False,
                    "status": "pending",
                }
            ]),
        )
        db.add(task)
        db.commit()
        task_id = task.id
        reservation = reserve_agent_task(db, task_id, "owner")
        assert reservation is not None
    finally:
        db_generator.close()

    response = client.post(f"/api/v1/agent/tasks/{task_id}/execute")
    assert response.status_code == 200
    assert response.json()["status"] == "running"
    assert not any(row["tool_name"] == "get_time" for row in client.get("/api/v1/tools/history").json())


def test_sync_agent_endpoint_completes_real_task_with_mocked_dispatch(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    from app.agents.registry import definition_fingerprint, get_agent_registry
    from app.models.entities import AgentTask

    dispatched: list[str] = []
    monkeypatch.setattr(
        ToolRegistry,
        "_dispatch",
        lambda _registry, name, _arguments: dispatched.append(name) or {"time": "mocked local time"},
    )
    db_generator = app.dependency_overrides[get_db]()
    db = next(db_generator)
    try:
        task = AgentTask(
            definition_fingerprint=definition_fingerprint(get_agent_registry().resolve("orbit.generalist", 1)),
            objective="Read the local clock",
            status="planned",
            steps_json=json.dumps([
                {
                    "id": 1,
                    "title": "Read the local clock",
                    "tool": "get_time",
                    "arguments": {},
                    "status": "pending",
                }
            ]),
        )
        db.add(task)
        db.commit()
        task_id = task.id
    finally:
        db_generator.close()

    response = client.post(f"/api/v1/agent/tasks/{task_id}/execute")

    assert response.status_code == 200
    assert response.json()["status"] == "completed"
    assert response.json()["owner_id"] == "owner"
    assert response.json()["agent_id"] == "orbit.generalist"
    assert response.json()["registry_version"] == 1
    assert response.json()["definition_fingerprint"]
    assert response.json()["privacy_ceiling"] == "local_only"
    assert response.json()["last_execution_id"]
    assert json.loads(response.json()["steps_json"])[0]["status"] == "completed"
    assert dispatched == ["get_time"]
    registry_response = client.get("/api/v1/agent/registry")
    assert registry_response.status_code == 200
    assert registry_response.json()[0]["agent_id"] == "orbit.generalist"
    assert len(registry_response.json()[0]["definition_fingerprint"]) == 64
    execution_response = client.get(f"/api/v1/agent/tasks/{task_id}/executions")
    assert execution_response.status_code == 200
    assert execution_response.json()[0]["id"] == response.json()["last_execution_id"]
    assert execution_response.json()[0]["task_id"] == task_id
    assert execution_response.json()[0]["agent_id"] == "orbit.generalist"


def test_agent_plan_persists_explicit_privacy_ceiling_and_rejects_unknown_value(client: TestClient) -> None:
    local_default = client.post("/api/v1/agent/plan", json={"objective": "Check local time"})
    assert local_default.status_code == 201
    assert local_default.json()["privacy_ceiling"] == "local_only"

    cloud_opt_in = client.post(
        "/api/v1/agent/plan",
        json={"objective": "Draft a generic public description", "privacy_ceiling": "cloud_allowed"},
    )
    assert cloud_opt_in.status_code == 201
    assert cloud_opt_in.json()["privacy_ceiling"] == "cloud_allowed"

    invalid = client.post(
        "/api/v1/agent/plan",
        json={"objective": "Check local time", "privacy_ceiling": "unrestricted"},
    )
    assert invalid.status_code == 422


def test_agent_failure_recovery_api_persists_owner_scoped_safe_assessment(client: TestClient) -> None:
    from uuid import uuid4

    from app.agents.registry import definition_fingerprint, get_agent_registry
    from app.models.entities import AgentExecution, AgentTask, BackgroundJob

    definition = get_agent_registry().resolve("orbit.generalist")
    task_id, job_id, execution_id = str(uuid4()), str(uuid4()), str(uuid4())
    with app.state.test_session_factory() as db:
        task = AgentTask(
            id=task_id,
            owner_id="owner",
            agent_id=definition.agent_id,
            registry_version=definition.version,
            definition_fingerprint=definition_fingerprint(definition),
            privacy_ceiling="local_only",
            routing_task_type="general",
            objective="Summarize the local project status.",
            status="failed",
            steps_json="[]",
            last_execution_id=execution_id,
        )
        job = BackgroundJob(
            id=job_id,
            owner_id="owner",
            job_type="agent_task_execution",
            resource_key=task_id,
            input_json="{}",
            state="failed",
            attempt_count=1,
            max_attempts=3,
            retry_safe=False,
            error_classification="provider_unavailable",
            error_summary="API key=must-not-be-returned",
            idempotency_key=f"recovery-api-{job_id[:12]}",
        )
        execution = AgentExecution(
            id=execution_id,
            owner_id="owner",
            agent_id=definition.agent_id,
            registry_version=definition.version,
            definition_fingerprint=definition_fingerprint(definition),
            privacy_ceiling="local_only",
            task_id=task_id,
            job_id=job_id,
            status="failed",
            checkpoint_version=0,
            ownership_generation=1,
        )
        db.add_all((task, job, execution))
        db.commit()

    assessed = client.post(f"/api/v1/agent/tasks/{task_id}/recoveries/assess")
    assert assessed.status_code == 200
    payload = assessed.json()
    assert payload["classification"] == "agent_provider_unavailability"
    assert payload["status"] == "proposed"
    assert payload["history"][0]["event_type"] == "assessed"
    assert "must-not-be-returned" not in assessed.text
    duplicate = client.post(f"/api/v1/agent/tasks/{task_id}/recoveries/assess")
    assert duplicate.status_code == 200
    assert duplicate.json()["id"] == payload["id"]
    listed = client.get(f"/api/v1/agent/tasks/{task_id}/recoveries")
    assert listed.status_code == 200
    assert [item["id"] for item in listed.json()] == [payload["id"]]
    wrong_owner_task = str(uuid4())
    assert client.get(f"/api/v1/agent/tasks/{wrong_owner_task}/recoveries").status_code == 404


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
