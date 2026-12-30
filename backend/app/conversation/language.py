from __future__ import annotations

import re
from typing import Literal, cast

from app.core.text import normalize_unicode_text

ChatLanguage = Literal["en", "hi", "hinglish"]
SUPPORTED_CHAT_LANGUAGES: tuple[ChatLanguage, ...] = ("en", "hi", "hinglish")

_HINGLISH_MARKERS = frozenset(
    {
        "aap",
        "acha",
        "achha",
        "batao",
        "chahiye",
        "hai",
        "hain",
        "ka",
        "kar",
        "karo",
        "ke",
        "ki",
        "kya",
        "mein",
        "mujhe",
        "mera",
        "meri",
        "nahi",
        "se",
        "theek",
        "toh",
        "tum",
    }
)
_HINDI_MARKERS = frozenset(
    {
        "और",
        "आप",
        "आज",
        "कृपया",
        "करें",
        "का",
        "की",
        "के",
        "को",
        "क्या",
        "कैसे",
        "खोजें",
        "मुझे",
        "मेरा",
        "में",
        "नमस्ते",
        "नहीं",
        "बताओ",
        "बताएं",
        "मैं",
        "यह",
        "हैं",
        "है",
    }
)
_OTHER_INDIAN_SCRIPT_RANGES = (
    (0x0980, 0x09FF),  # Bengali/Assamese
    (0x0A00, 0x0A7F),  # Punjabi (Gurmukhi)
    (0x0A80, 0x0AFF),  # Gujarati
    (0x0B00, 0x0B7F),  # Odia
    (0x0B80, 0x0BFF),  # Tamil
    (0x0C00, 0x0C7F),  # Telugu
    (0x0C80, 0x0CFF),  # Kannada
    (0x0D00, 0x0D7F),  # Malayalam
)


def normalize_chat_language(value: str) -> ChatLanguage | Literal["auto"]:
    normalized = value.strip().lower()
    if normalized == "auto":
        return "auto"
    if normalized in SUPPORTED_CHAT_LANGUAGES:
        return cast(ChatLanguage, normalized)
    return "en"


def detect_chat_language(text: str) -> ChatLanguage | None:
    """Detect supported English, Devanagari Hindi, or Latin-script Hinglish heuristically."""
    normalized = normalize_unicode_text(text)
    devanagari_letters = sum("\u0900" <= char <= "\u097f" for char in normalized)
    if devanagari_letters:
        words = set(re.findall(r"[\u0900-\u097f]+", normalized))
        return "hi" if words & _HINDI_MARKERS else None

    if any(any(start <= ord(char) <= end for start, end in _OTHER_INDIAN_SCRIPT_RANGES) for char in normalized):
        return None

    latin_words = re.findall(r"[a-zA-Z]+", normalized.lower())
    if not latin_words:
        return None
    marker_count = sum(word in _HINGLISH_MARKERS for word in latin_words)
    if marker_count >= 2:
        return "hinglish"
    return "en"


def resolve_chat_language(
    requested: str,
    text: str,
    previous_language: str | None = None,
) -> ChatLanguage:
    normalized_request = normalize_chat_language(requested)
    if normalized_request != "auto":
        return normalized_request
    detected = detect_chat_language(text)
    if detected:
        return detected
    previous = normalize_chat_language(previous_language or "en")
    return previous if previous != "auto" else "en"
