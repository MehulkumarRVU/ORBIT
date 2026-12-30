from __future__ import annotations

from unittest.mock import Mock

import pytest

from app.main import create_app, lifespan


@pytest.mark.asyncio
async def test_application_lifespan_initializes_and_shuts_down_cleanly(monkeypatch: pytest.MonkeyPatch) -> None:
    events: list[str] = []
    monkeypatch.setattr("app.main.init_db", lambda: events.append("database_initialized"))
    logger = Mock()
    monkeypatch.setattr("app.main.logger", logger)

    async with lifespan(create_app()):
        events.append("serving")

    assert events == ["database_initialized", "serving"]
    assert logger.info.call_count == 2


@pytest.mark.asyncio
async def test_application_lifespan_does_not_enter_service_after_startup_failure(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    logger = Mock()

    def fail_init() -> None:
        raise RuntimeError("database unavailable")

    monkeypatch.setattr("app.main.init_db", fail_init)
    monkeypatch.setattr("app.main.logger", logger)
    context = lifespan(create_app())

    with pytest.raises(RuntimeError, match="database unavailable"):
        await context.__aenter__()

    logger.info.assert_not_called()
