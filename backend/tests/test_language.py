from __future__ import annotations

import unicodedata
from unittest.mock import AsyncMock

import pytest

from app.core.config import Settings
from app.conversation.language import detect_chat_language, resolve_chat_language
from app.core.text import normalize_unicode_text
from app.intelligence.base import ProviderResult
from app.intelligence.router import IntelligenceRouter
from app.conversation.service import build_system_prompt


def test_detects_supported_english_hindi_and_hinglish() -> None:
    assert detect_chat_language("Please explain this Python function") == "en"
    assert detect_chat_language("नमस्ते, मुझे आज मदद चाहिए") == "hi"
    assert detect_chat_language("Mujhe Python function explain karo") == "hinglish"


def test_unsupported_indian_script_is_not_claimed_as_supported_language() -> None:
    assert detect_chat_language("தமிழில் பதில் சொல்லவும்") is None


def test_auto_detection_uses_previous_language_for_ambiguous_follow_up() -> None:
    assert resolve_chat_language("auto", "...", previous_language="hi") == "hi"
    assert resolve_chat_language("auto", "...", previous_language="unknown") == "en"


def test_explicit_language_selection_overrides_text_detection() -> None:
    assert resolve_chat_language("en", "नमस्ते, मुझे मदद चाहिए") == "en"
    assert resolve_chat_language("hi", "Please explain this") == "hi"


def test_system_prompt_sets_consistent_response_language() -> None:
    assert "Hindi using Devanagari" in build_system_prompt("hi", [])
    assert "Hinglish using Latin script" in build_system_prompt("hinglish", [])
    assert "English" in build_system_prompt("en", [])


def test_unicode_text_is_canonicalized_without_losing_content() -> None:
    decomposed = "Cafe\u0301 — नमस्ते ORBIT"
    normalized = normalize_unicode_text(decomposed)
    assert normalized == "Café — नमस्ते ORBIT"
    assert unicodedata.is_normalized("NFC", normalized)


@pytest.mark.asyncio
async def test_private_multilingual_request_stays_on_local_ollama_route() -> None:
    router = IntelligenceRouter(
        Settings(
            cloud_provider="openai_compatible",
            cloud_api_key="test-only-dummy-key",
            cloud_base_url="https://example.invalid/v1",
        )
    )
    router.local.generate = AsyncMock(
        return_value=ProviderResult("नमस्ते", "ollama", "test-model", 1)
    )
    router.cloud.generate = AsyncMock(
        return_value=ProviderResult("cloud", "cloud", "test-model", 1)
    )

    routed = await router.generate(
        [{"role": "system", "content": "Respond in Hindi."}],
        preference="auto",
        is_private=True,
        privacy_ceiling="local_only",
    )

    assert routed.result.provider == "ollama"
    router.local.generate.assert_awaited_once()
    router.cloud.generate.assert_not_awaited()
