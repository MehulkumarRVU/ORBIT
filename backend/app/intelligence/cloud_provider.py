from __future__ import annotations

import time

import httpx

from app.core.config import Settings
from app.intelligence.base import AIProviderError, ProviderResult


class CloudProvider:
    """Optional cloud AI provider (Gemini or OpenAI-compatible REST).

    Strictly opt-in via environment variables. Never called without an API key.
    """

    kind = "cloud"

    def __init__(self, settings: Settings) -> None:
        self.provider_type = settings.cloud_provider.strip().lower()
        self.api_key = settings.cloud_api_key.strip()
        self.default_model = settings.cloud_model.strip()
        self.base_url = settings.cloud_base_url.strip().rstrip("/")
        self.name = self.provider_type if self.provider_type != "none" else "cloud"

    @property
    def is_configured(self) -> bool:
        return self.provider_type in {"gemini", "openai_compatible"} and bool(self.api_key)

    async def health_check(self) -> tuple[bool, list[str]]:
        if not self.is_configured:
            return False, []
        model = self.default_model or (
            "gemini-2.0-flash" if self.provider_type == "gemini" else "gpt-4o-mini"
        )
        return True, [model]

    async def generate(self, messages: list[dict[str, str]], model: str | None = None) -> ProviderResult:
        if not self.is_configured:
            raise AIProviderError("Cloud provider is not configured (set ORBIT_CLOUD_PROVIDER and ORBIT_CLOUD_API_KEY).")

        if self.provider_type == "gemini":
            return await self._generate_gemini(messages, model or self.default_model or "gemini-2.0-flash")
        return await self._generate_openai_compatible(messages, model or self.default_model or "gpt-4o-mini")

    async def _generate_gemini(self, messages: list[dict[str, str]], model: str) -> ProviderResult:
        system_parts = [m["content"] for m in messages if m["role"] == "system"]
        contents = []
        for m in messages:
            if m["role"] == "system":
                continue
            role = "model" if m["role"] == "assistant" else "user"
            contents.append({"role": role, "parts": [{"text": m["content"]}]})

        payload: dict = {"contents": contents}
        if system_parts:
            payload["system_instruction"] = {"parts": [{"text": "\n".join(system_parts)}]}

        url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
        start = time.perf_counter()
        try:
            async with httpx.AsyncClient(timeout=60.0) as client:
                resp = await client.post(url, params={"key": self.api_key}, json=payload)
                resp.raise_for_status()
                data = resp.json()
        except Exception as exc:
            # Gemini receives its key in the query string; exception messages can include the full URL.
            raise AIProviderError(f"Gemini request failed ({type(exc).__name__}).") from exc

        latency_ms = int((time.perf_counter() - start) * 1000)
        candidates = data.get("candidates") or []
        parts = ((candidates[0].get("content") or {}).get("parts") or []) if candidates else []
        text = "".join(p.get("text", "") for p in parts).strip()
        if not text:
            raise AIProviderError("Gemini returned an empty response")

        return ProviderResult(text=text, provider="gemini", model=model, latency_ms=latency_ms)

    async def _generate_openai_compatible(self, messages: list[dict[str, str]], model: str) -> ProviderResult:
        base = self.base_url or "https://api.openai.com/v1"
        url = f"{base}/chat/completions"
        start = time.perf_counter()
        try:
            async with httpx.AsyncClient(timeout=60.0) as client:
                resp = await client.post(
                    url,
                    headers={"Authorization": f"Bearer {self.api_key}"},
                    json={"model": model, "messages": messages},
                )
                resp.raise_for_status()
                data = resp.json()
        except Exception as exc:
            # Avoid logging request URLs or response bodies that may contain configured credentials.
            raise AIProviderError(f"Cloud OpenAI-compatible request failed ({type(exc).__name__}).") from exc

        latency_ms = int((time.perf_counter() - start) * 1000)
        choices = data.get("choices") or []
        text = ((choices[0].get("message") or {}).get("content") or "").strip() if choices else ""
        if not text:
            raise AIProviderError("Cloud provider returned an empty response")

        return ProviderResult(text=text, provider="openai_compatible", model=model, latency_ms=latency_ms)
