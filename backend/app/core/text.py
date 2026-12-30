from __future__ import annotations

import unicodedata


def normalize_unicode_text(value: str) -> str:
    """Canonicalize user text without changing its visible language/content."""
    return unicodedata.normalize("NFC", value)
