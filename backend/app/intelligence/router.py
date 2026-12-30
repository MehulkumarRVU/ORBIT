from __future__ import annotations

from dataclasses import dataclass

from app.core.config import Settings, get_settings
from app.core.logging import logger
from app.intelligence.base import AIProviderError, ProviderResult
from app.intelligence.cloud_provider import CloudProvider
from app.intelligence.local_provider import OllamaProvider
from app.schemas.schemas import ProviderInfo


@dataclass(slots=True)
class RoutedResponse:
    result: ProviderResult
    fallback_used: bool


class IntelligenceRouter:
    """Privacy-aware hybrid router: local Ollama first, optional cloud opt-in."""

    def __init__(self, settings: Settings | None = None) -> None:
        self.settings = settings or get_settings()
        self.local = OllamaProvider(self.settings)
        self.cloud = CloudProvider(self.settings)

    async def list_providers(self) -> list[ProviderInfo]:
        local_ok, local_models = await self.local.health_check()
        cloud_ok, cloud_models = await self.cloud.health_check()
        return [
            ProviderInfo(
                name=self.local.name,
                kind="local",
                available=local_ok,
                models=local_models,
                default_model=local_models[0] if local_models else self.local.default_model,
                details="Local-first inference via Ollama (₹0, offline capable).",
            ),
            ProviderInfo(
                name=self.cloud.name,
                kind="cloud",
                available=cloud_ok,
                models=cloud_models,
                default_model=cloud_models[0] if cloud_models else "",
                details=(
                    "Configured via environment variables."
                    if cloud_ok
                    else "Optional: set ORBIT_CLOUD_PROVIDER and ORBIT_CLOUD_API_KEY in backend/.env."
                ),
            ),
        ]

    async def generate(
        self,
        messages: list[dict[str, str]],
        preference: str = "auto",
        model: str | None = None,
        is_private: bool = False,
        privacy_ceiling: str | None = None,
    ) -> RoutedResponse:
        pref = preference.strip().lower()

        if privacy_ceiling not in {"local_only", "cloud_allowed"}:
            raise ValueError("Inference privacy ceiling is missing or invalid.")

        # These are hard dispatch constraints, not planner hints. They override
        # `auto` fallback and explicit cloud preference at the provider boundary.
        if is_private or privacy_ceiling == "local_only":
            pref = "local"

        if pref == "cloud":
            if self.cloud.is_configured:
                try:
                    res = await self.cloud.generate(messages, model=model)
                    return RoutedResponse(result=res, fallback_used=False)
                except AIProviderError as exc:
                    logger.warning("Cloud provider failed, falling back to local Ollama: %s", exc)
                    res = await self.local.generate(messages, model=None)
                    return RoutedResponse(result=res, fallback_used=True)
            res = await self.local.generate(messages, model=model)
            return RoutedResponse(result=res, fallback_used=True)

        # Default: local-first
        try:
            res = await self.local.generate(messages, model=model)
            return RoutedResponse(result=res, fallback_used=False)
        except AIProviderError as local_exc:
            if not is_private and pref == "auto" and self.cloud.is_configured:
                logger.warning("Local provider unavailable, falling back to cloud: %s", local_exc)
                res = await self.cloud.generate(messages, model=None)
                return RoutedResponse(result=res, fallback_used=True)
            raise local_exc

    async def generate_with_offline_fallback(
        self,
        messages: list[dict[str, str]],
        fallback_text: str,
        preference: str = "auto",
        model: str | None = None,
        is_private: bool = False,
        privacy_ceiling: str | None = None,
    ) -> RoutedResponse:
        try:
            return await self.generate(
                messages,
                preference=preference,
                model=model,
                is_private=is_private,
                privacy_ceiling=privacy_ceiling,
            )
        except AIProviderError as exc:
            logger.warning("All AI providers unavailable (%s); returning deterministic helper draft.", exc)
            return RoutedResponse(
                result=ProviderResult(
                    text=fallback_text,
                    provider="offline_template",
                    model="deterministic-v1",
                    latency_ms=0,
                ),
                fallback_used=True,
            )


def get_router() -> IntelligenceRouter:
    return IntelligenceRouter()
