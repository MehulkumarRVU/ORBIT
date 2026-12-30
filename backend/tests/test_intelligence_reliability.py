from __future__ import annotations

from unittest.mock import AsyncMock

import httpx
import pytest

from app.core.config import Settings
from app.intelligence.base import AIProviderError, ProviderResult
from app.intelligence.cloud_provider import CloudProvider
from app.intelligence.local_provider import OllamaProvider
from app.intelligence.router import IntelligenceRouter


MESSAGES = [{"role": "user", "content": "hello"}]


def _result(text: str, provider: str) -> ProviderResult:
    return ProviderResult(text=text, provider=provider, model="fixture-model", latency_ms=1)


@pytest.mark.asyncio
async def test_auto_prefers_ollama_without_contacting_configured_cloud() -> None:
    router = IntelligenceRouter(
        Settings(cloud_provider="openai_compatible", cloud_api_key="test-key")
    )
    router.local.generate = AsyncMock(return_value=_result("local", "ollama"))
    router.cloud.generate = AsyncMock(return_value=_result("cloud", "openai_compatible"))

    routed = await router.generate(MESSAGES, preference="auto", privacy_ceiling="cloud_allowed")

    assert routed.result.text == "local"
    assert routed.fallback_used is False
    router.local.generate.assert_awaited_once()
    router.cloud.generate.assert_not_awaited()


@pytest.mark.asyncio
async def test_auto_falls_back_to_cloud_only_after_local_failure() -> None:
    router = IntelligenceRouter(
        Settings(cloud_provider="openai_compatible", cloud_api_key="test-key")
    )
    router.local.generate = AsyncMock(side_effect=AIProviderError("local unavailable"))
    router.cloud.generate = AsyncMock(return_value=_result("cloud", "openai_compatible"))

    routed = await router.generate(MESSAGES, preference="auto", privacy_ceiling="cloud_allowed")

    assert routed.result.provider == "openai_compatible"
    assert routed.fallback_used is True
    router.cloud.generate.assert_awaited_once()


@pytest.mark.asyncio
async def test_explicit_cloud_failure_falls_back_to_local() -> None:
    router = IntelligenceRouter(
        Settings(cloud_provider="openai_compatible", cloud_api_key="test-key")
    )
    router.local.generate = AsyncMock(return_value=_result("local", "ollama"))
    router.cloud.generate = AsyncMock(side_effect=AIProviderError("cloud unavailable"))

    routed = await router.generate(MESSAGES, preference="cloud", privacy_ceiling="cloud_allowed")

    assert routed.result.provider == "ollama"
    assert routed.fallback_used is True
    router.cloud.generate.assert_awaited_once()
    router.local.generate.assert_awaited_once()


@pytest.mark.asyncio
async def test_private_cloud_preference_is_overridden_to_local() -> None:
    router = IntelligenceRouter(
        Settings(cloud_provider="openai_compatible", cloud_api_key="test-key")
    )
    router.local.generate = AsyncMock(return_value=_result("private local", "ollama"))
    router.cloud.generate = AsyncMock(return_value=_result("cloud leak", "openai_compatible"))

    routed = await router.generate(MESSAGES, preference="cloud", is_private=True, privacy_ceiling="cloud_allowed")

    assert routed.result.text == "private local"
    assert routed.fallback_used is False
    router.local.generate.assert_awaited_once()
    router.cloud.generate.assert_not_awaited()


@pytest.mark.asyncio
async def test_unconfigured_explicit_cloud_reports_local_fallback() -> None:
    router = IntelligenceRouter(Settings(cloud_provider="none"))
    router.local.generate = AsyncMock(return_value=_result("local", "ollama"))

    routed = await router.generate(MESSAGES, preference="cloud", privacy_ceiling="cloud_allowed")

    assert routed.result.provider == "ollama"
    assert routed.fallback_used is True


@pytest.mark.asyncio
async def test_all_provider_failures_return_explicit_offline_template_metadata() -> None:
    router = IntelligenceRouter(
        Settings(cloud_provider="openai_compatible", cloud_api_key="test-key")
    )
    router.local.generate = AsyncMock(side_effect=AIProviderError("local unavailable"))
    router.cloud.generate = AsyncMock(side_effect=AIProviderError("cloud unavailable"))

    routed = await router.generate_with_offline_fallback(
        MESSAGES,
        fallback_text="Providers are offline.",
        preference="auto",
        privacy_ceiling="cloud_allowed",
    )

    assert routed.result.text == "Providers are offline."
    assert routed.result.provider == "offline_template"
    assert routed.fallback_used is True


@pytest.mark.asyncio
async def test_ollama_health_failure_is_reported_as_unavailable(monkeypatch: pytest.MonkeyPatch) -> None:
    class BrokenClient:
        def __init__(self, **_kwargs: object) -> None:
            pass

        async def __aenter__(self) -> BrokenClient:
            return self

        async def __aexit__(self, *_args: object) -> None:
            return None

        async def get(self, _url: str) -> None:
            raise httpx.ConnectError("connection refused")

    monkeypatch.setattr("app.intelligence.local_provider.httpx.AsyncClient", BrokenClient)
    provider = OllamaProvider(Settings())

    assert await provider.health_check() == (False, [])


@pytest.mark.asyncio
async def test_cloud_exception_does_not_expose_gemini_query_api_key(monkeypatch: pytest.MonkeyPatch) -> None:
    secret = "gemini-key-that-must-not-appear"

    class BrokenClient:
        def __init__(self, **_kwargs: object) -> None:
            pass

        async def __aenter__(self) -> BrokenClient:
            return self

        async def __aexit__(self, *_args: object) -> None:
            return None

        async def post(self, url: str, **_kwargs: object) -> None:
            request = httpx.Request("POST", f"{url}?key={secret}")
            raise httpx.ConnectError(f"failed request {request.url}", request=request)

    monkeypatch.setattr("app.intelligence.cloud_provider.httpx.AsyncClient", BrokenClient)
    provider = CloudProvider(
        Settings(cloud_provider="gemini", cloud_api_key=secret, cloud_model="gemini-test")
    )

    with pytest.raises(AIProviderError) as error:
        await provider.generate(MESSAGES)

    assert secret not in str(error.value)
    assert "ConnectError" in str(error.value)


@pytest.mark.asyncio
async def test_empty_local_model_response_is_not_reported_as_success(monkeypatch: pytest.MonkeyPatch) -> None:
    class Response:
        def raise_for_status(self) -> None:
            return None

        def json(self) -> dict[str, object]:
            return {"message": {"content": "  "}}

    class Client:
        def __init__(self, **_kwargs: object) -> None:
            pass

        async def __aenter__(self) -> Client:
            return self

        async def __aexit__(self, *_args: object) -> None:
            return None

        async def get(self, _url: str) -> Response:
            return Response()

        async def post(self, _url: str, **_kwargs: object) -> Response:
            return Response()

    monkeypatch.setattr("app.intelligence.local_provider.httpx.AsyncClient", Client)
    provider = OllamaProvider(Settings())

    with pytest.raises(AIProviderError, match="empty response"):
        await provider.generate(MESSAGES)
