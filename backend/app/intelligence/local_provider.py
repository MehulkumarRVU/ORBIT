from __future__ import annotations

import time

import httpx

from app.core.config import Settings
from app.intelligence.base import AIProviderError, ProviderResult


class OllamaProvider:
    """Local-first inference provider powered by Ollama."""

    name = "ollama"
    kind = "local"

    def __init__(self, settings: Settings) -> None:
        self.base_url = settings.ollama_base_url.rstrip("/")
        self.default_model = settings.ollama_model
        self.timeout = settings.ollama_timeout

    async def health_check(self) -> tuple[bool, list[str]]:
        try:
            async with httpx.AsyncClient(timeout=3.0) as client:
                resp = await client.get(f"{self.base_url}/api/tags")
                resp.raise_for_status()
                data = resp.json()
                models = [m.get("name", "") for m in data.get("models", []) if m.get("name")]
                return True, models
        except Exception:
            return False, []

    async def generate(self, messages: list[dict[str, str]], model: str | None = None) -> ProviderResult:
        available, installed = await self.health_check()
        if not available:
            raise AIProviderError("Ollama is not reachable at " + self.base_url)

        chosen_model = model or self.default_model
        if installed and chosen_model not in installed:
            chosen_model = installed[0]

        payload = {
            "model": chosen_model,
            "messages": messages,
            "stream": False,
        }

        start = time.perf_counter()
        try:
            async with httpx.AsyncClient(timeout=self.timeout) as client:
                resp = await client.post(f"{self.base_url}/api/chat", json=payload)
                resp.raise_for_status()
                data = resp.json()
        except httpx.TimeoutException as exc:
            raise AIProviderError(f"Ollama timed out after {self.timeout}s") from exc
        except Exception as exc:
            raise AIProviderError(f"Ollama request failed: {exc}") from exc

        latency_ms = int((time.perf_counter() - start) * 1000)
        text = (data.get("message") or {}).get("content", "").strip()
        if not text:
            raise AIProviderError("Ollama returned an empty response")

        return ProviderResult(
            text=text,
            provider=self.name,
            model=chosen_model,
            latency_ms=latency_ms,
        )
