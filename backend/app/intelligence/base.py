from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol


@dataclass(slots=True)
class ProviderResult:
    text: str
    provider: str
    model: str
    latency_ms: int


class AIProviderError(RuntimeError):
    """Raised when an AI provider fails or is unreachable."""


class AIProvider(Protocol):
    name: str
    kind: str  # local | cloud

    async def generate(self, messages: list[dict[str, str]], model: str | None = None) -> ProviderResult:
        ...

    async def health_check(self) -> tuple[bool, list[str]]:
        ...
