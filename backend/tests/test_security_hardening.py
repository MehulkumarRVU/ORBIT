from __future__ import annotations

import hashlib
import sys
from pathlib import Path

import pytest
from sqlalchemy import select
from sqlalchemy.orm import sessionmaker

from app.core.config import Settings
from app.core.database import create_db_engine, init_db
from app.models.entities import PairedDevice
from app.modules.pairing_service import PairingService
from app.schemas.schemas import PairedDeviceCreate
from app.tools import application_launcher


def test_default_launcher_allowlist_excludes_shells_and_opens_settings_safely(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    assert "cmd" not in application_launcher.ALLOWED_APPS
    assert "powershell" not in application_launcher.ALLOWED_APPS
    with pytest.raises(ValueError):
        application_launcher.launch_application("cmd")
    with pytest.raises(ValueError):
        application_launcher.launch_application("powershell")

    if sys.platform != "win32":
        pytest.skip("Windows Settings launch behavior is Windows-only.")

    opened: list[str] = []
    launched_commands: list[list[str]] = []
    monkeypatch.setattr(application_launcher.os, "startfile", opened.append, raising=False)
    monkeypatch.setattr(
        application_launcher.subprocess,
        "Popen",
        lambda command, **_kwargs: launched_commands.append(command),
    )

    result = application_launcher.launch_application("settings")
    assert opened == ["ms-settings:"]
    assert launched_commands == []
    assert result == {"launched": "settings", "executable": "ms-settings:"}


def test_launcher_invokes_only_the_allowlisted_binary_without_a_shell(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    launched: list[tuple[list[str], dict[str, object]]] = []
    monkeypatch.setattr(application_launcher.shutil, "which", lambda _binary: r"C:\Windows\System32\notepad.exe")
    monkeypatch.setattr(
        application_launcher.subprocess,
        "Popen",
        lambda command, **kwargs: launched.append((command, kwargs)),
    )

    result = application_launcher.launch_application("notepad")
    assert result["launched"] == "notepad"
    assert launched[0][0] == [r"C:\Windows\System32\notepad.exe"]
    assert launched[0][1]["shell"] is False
    with pytest.raises(ValueError):
        application_launcher.launch_application("notepad.exe & calc.exe")


def test_file_tools_default_only_to_orbit_workspace() -> None:
    settings = Settings(allowed_paths="")
    orbit_workspace = Path(__file__).resolve().parents[2]
    assert settings.allowed_path_list == [orbit_workspace]


def test_pairing_uses_full_hash_and_rejects_invalid_or_inactive_tokens(tmp_path: Path) -> None:
    engine = create_db_engine(f"sqlite:///{tmp_path / 'pairing.db'}")
    init_db(target_engine=engine)
    SessionMaker = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)

    try:
        with SessionMaker() as db:
            device, raw_token = PairingService(db).create_device(PairedDeviceCreate(device_name="Pixel"))
            stored = db.scalar(select(PairedDevice).where(PairedDevice.id == device.id))
            assert stored is not None
            assert stored.token_hash == hashlib.sha256(raw_token.encode("utf-8")).hexdigest()
            assert len(stored.token_hash) == 64
            assert raw_token != stored.token_hash
            assert raw_token not in stored.token_preview

            verified = PairingService(db).verify_token(raw_token)
            assert verified is not None
            assert verified.id == device.id
            assert verified.last_seen_at is not None
            assert PairingService(db).verify_token("invalid-token") is None

            stored.is_active = False
            db.commit()
            assert PairingService(db).verify_token(raw_token) is None
    finally:
        engine.dispose()


def test_existing_paired_devices_schema_gets_additive_hash_column(tmp_path: Path) -> None:
    engine = create_db_engine(f"sqlite:///{tmp_path / 'legacy_pairing.db'}")
    try:
        with engine.begin() as connection:
            connection.exec_driver_sql(
                """
                CREATE TABLE paired_devices (
                    id VARCHAR(36) PRIMARY KEY,
                    device_name VARCHAR(120) NOT NULL,
                    platform VARCHAR(40) NOT NULL,
                    pairing_code VARCHAR(64) NOT NULL UNIQUE,
                    token_preview VARCHAR(24) NOT NULL,
                    permissions VARCHAR(300) NOT NULL,
                    is_active BOOLEAN NOT NULL,
                    created_at DATETIME NOT NULL,
                    last_seen_at DATETIME
                )
                """
            )
            connection.exec_driver_sql(
                """
                INSERT INTO paired_devices (
                    id, device_name, platform, pairing_code, token_preview,
                    permissions, is_active, created_at, last_seen_at
                ) VALUES (
                    'legacy-device', 'Legacy phone', 'android', 'ORB-123456',
                    'sha256:legacy...', 'chat', 1, '2025-01-01 00:00:00', NULL
                )
                """
            )

        init_db(target_engine=engine)
        with engine.connect() as connection:
            columns = {
                row[1] for row in connection.exec_driver_sql("PRAGMA table_info(paired_devices)").all()
            }
            indexes = {
                row[1] for row in connection.exec_driver_sql("PRAGMA index_list(paired_devices)").all()
            }
            legacy_hash = connection.exec_driver_sql(
                "SELECT token_hash FROM paired_devices WHERE id = 'legacy-device'"
            ).scalar_one()

        assert "token_hash" in columns
        assert "ix_paired_devices_token_hash" in indexes
        assert legacy_hash is None
    finally:
        engine.dispose()
