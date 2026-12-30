from __future__ import annotations

from collections.abc import Generator
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from app.core.config import Settings
from app.core.database import create_db_engine, get_db, init_db
from app.main import app
from app.models.entities import Conversation, Memory, ToolExecution


def _jpeg(width: int = 640, height: int = 480) -> bytes:
    # Minimal baseline JPEG marker framing for the structural capture validator.
    frame = bytes((8, height >> 8, height & 255, width >> 8, width & 255, 1, 1, 0x11, 0))
    sof = b"\xff\xc0" + (len(frame) + 2).to_bytes(2, "big") + frame
    sos_data = bytes((1, 1, 0, 0, 63, 0))
    sos = b"\xff\xda" + (len(sos_data) + 2).to_bytes(2, "big") + sos_data
    return b"\xff\xd8" + sof + sos + b"\x01\xff\xd9"


@pytest.fixture()
def capture_env(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> Generator[tuple[TestClient, sessionmaker[Session]], None, None]:
    engine = create_db_engine(f"sqlite:///{tmp_path / 'capture-test.db'}")
    sessions = sessionmaker(bind=engine, autoflush=False, autocommit=False, expire_on_commit=False)
    init_db(target_engine=engine)

    def override_db() -> Generator[Session, None, None]:
        db = sessions()
        try:
            yield db
        finally:
            db.close()

    app.dependency_overrides[get_db] = override_db
    monkeypatch.setattr("app.security.auth.get_settings", lambda: Settings(api_token=""))
    with TestClient(app) as client:
        yield client, sessions
    app.dependency_overrides.clear()
    engine.dispose()


def test_capture_validates_one_frame_then_discards_without_persistence(capture_env) -> None:
    client, sessions = capture_env
    image = _jpeg()
    response = client.post("/api/v1/screen/capture", content=image, headers={"content-type": "image/jpeg"})
    assert response.status_code == 200
    assert response.json()["stored"] is False
    assert response.json()["width"] == 640
    assert response.json()["height"] == 480

    with sessions() as db:
        assert db.scalar(select(Conversation.id)) is None
        assert db.scalar(select(Memory.id)) is None
        audits = db.scalars(select(ToolExecution).where(ToolExecution.tool_name == "policy:screen_capture")).all()
        assert len(audits) == 1
        assert image.hex() not in audits[0].input_json
        assert "byte_count" in audits[0].input_json


def test_capture_requires_owner_token_when_configured(capture_env, monkeypatch: pytest.MonkeyPatch) -> None:
    client, _sessions = capture_env
    monkeypatch.setattr("app.security.auth.get_settings", lambda: Settings(api_token="screen-test-token"))
    headers = {"content-type": "image/jpeg"}
    assert client.post("/api/v1/screen/capture", content=_jpeg(), headers=headers).status_code == 401
    headers["authorization"] = "Bearer screen-test-token"
    assert client.post("/api/v1/screen/capture", content=_jpeg(), headers=headers).status_code == 200


def test_capture_is_rejected_while_emergency_stop_is_active(capture_env) -> None:
    client, _sessions = capture_env
    stopped = client.post("/api/v1/security/emergency-stop", json={"reason": "capture test"})
    assert stopped.status_code == 200
    result = client.post(
        "/api/v1/screen/capture", content=_jpeg(), headers={"content-type": "image/jpeg"}
    )
    assert result.status_code == 409
    assert "Emergency Stop" in result.json()["detail"]


@pytest.mark.parametrize(
    ("body", "content_type", "expected_status"),
    [
        (b"not an image", "image/jpeg", 422),
        (_jpeg()[:-2], "image/jpeg", 422),
        (_jpeg(1921, 1080), "image/jpeg", 413),
        (_jpeg(), "image/png", 415),
    ],
)
def test_capture_rejects_invalid_type_data_and_dimensions(
    capture_env,
    body: bytes,
    content_type: str,
    expected_status: int,
) -> None:
    client, _sessions = capture_env
    result = client.post("/api/v1/screen/capture", content=body, headers={"content-type": content_type})
    assert result.status_code == expected_status


def test_capture_rejects_oversized_payload_before_validation(capture_env) -> None:
    client, _sessions = capture_env
    result = client.post(
        "/api/v1/screen/capture",
        content=b"x" * (2 * 1024 * 1024 + 1),
        headers={"content-type": "image/jpeg"},
    )
    assert result.status_code == 413


def test_capture_stop_and_malformed_errors_do_not_create_capture_audit(capture_env) -> None:
    client, sessions = capture_env
    for body in (b"broken", b"\xff\xd8\xff\xd9"):
        result = client.post("/api/v1/screen/capture", content=body, headers={"content-type": "image/jpeg"})
        assert result.status_code == 422
    with sessions() as db:
        assert db.scalar(select(ToolExecution.id).where(ToolExecution.tool_name == "policy:screen_capture")) is None


def test_capture_never_invokes_local_or_cloud_inference(capture_env, monkeypatch: pytest.MonkeyPatch) -> None:
    client, _sessions = capture_env
    calls: list[str] = []

    async def record_local(*_args, **_kwargs):
        calls.append("local")
        raise AssertionError("capture foundation must not invoke inference")

    async def record_cloud(*_args, **_kwargs):
        calls.append("cloud")
        raise AssertionError("capture foundation must not invoke inference")

    monkeypatch.setattr("app.intelligence.local_provider.OllamaProvider.generate", record_local)
    monkeypatch.setattr("app.intelligence.cloud_provider.CloudProvider.generate", record_cloud)
    result = client.post(
        "/api/v1/screen/capture", content=_jpeg(), headers={"content-type": "image/jpeg"}
    )
    assert result.status_code == 200
    assert calls == []


def test_existing_security_authority_still_fails_closed_for_unregistered_actions(capture_env) -> None:
    client, sessions = capture_env
    from app.security.authority import SecurityAuthority

    with sessions() as db:
        decision = SecurityAuthority(db).authorize("unregistered_screen_action")
        assert not decision.allowed
        assert decision.zone == "red"
