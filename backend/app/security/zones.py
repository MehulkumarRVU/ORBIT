from __future__ import annotations

import re

GREEN = "green"
YELLOW = "yellow"
RED = "red"

# Actions strictly prohibited from autonomous or approval-based execution.
RED_ZONE_ACTIONS: frozenset[str] = frozenset(
    {
        "store_upi_pin",
        "store_bank_password",
        "store_otp",
        "transfer_money",
        "take_loan",
        "open_financial_account",
        "sign_legal_agreement",
        "impersonate_owner",
        "spam_outreach",
        "delete_audit_logs",
        "arbitrary_shell",
        "bypass_security",
        "rm_rf_everything",
    }
)

# Actions requiring a single-use, exact-payload ApprovalRequest or an active daily policy limit.
YELLOW_ZONE_ACTIONS: frozenset[str] = frozenset(
    {
        "launch_app",
        "email_send",
        "email_approve",
        "agent_execute",
        "social_publish",
        "social_approve",
        "send_proposal",
        "send_quotation",
        "send_contract",
        "payment_request",
        "outbound_call",
        "permanent_delete",
    }
)

# Actions allowed automatically when Emergency Stop is NOT active.
GREEN_ZONE_ACTIONS: frozenset[str] = frozenset(
    {
        "system_status",
        "list_allowed_apps",
        "get_time",
        "search_files",
        "analyze_project",
        "agent_plan",
        "memory_read",
        "memory_write",
        "chat",
        "screen_capture",
        "email_draft",
        "social_draft",
        "video_render",
        "video_script",
        "proposal_draft",
        "research",
        "agent_runtime",
        "approval_request",
        "approval_decision",
        "policy_update",
        "pairing_device_create",
        "freelance_write",
        "income_record",
    }
)

# Patterns detecting Red Zone sensitive financial credentials (never store in memory/logs/prompts).
_SECRET_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("upi_pin", re.compile(r"\bupi\s*pin\b", re.IGNORECASE)),
    ("bank_password", re.compile(r"\b(bank|net\s*banking|atm)\s*(password|passcode|pin)\b", re.IGNORECASE)),
    ("otp_secret", re.compile(r"\b(otp|one[\s-]*time[\s-]*password)\s*(is|:|=)?\s*\d{4,8}\b", re.IGNORECASE)),
    ("card_cvv", re.compile(r"\bcvv\s*(is|:|=)?\s*\d{3,4}\b", re.IGNORECASE)),
)

_AUDIT_CREDENTIAL_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"\bBearer\s+[A-Za-z0-9._~+/-]{8,}=*", re.IGNORECASE),
    re.compile(r"\b(?:sk-[A-Za-z0-9_-]{12,}|gh[pousr]_[A-Za-z0-9_]{16,}|AIza[A-Za-z0-9_-]{24,}|xox[baprs]-[A-Za-z0-9-]{12,})\b"),
    re.compile(
        r"\b(?:api[_-]?key|access[_-]?token|refresh[_-]?token|client[_-]?secret|"
        r"password|passwd|credential)\s*[:=]\s*['\"]?[^\s,;}'\"]{8,}",
        re.IGNORECASE,
    ),
)
_AUDIT_SENSITIVE_KEY_PARTS = (
    "apikey",
    "accesstoken",
    "refreshtoken",
    "token",
    "clientsecret",
    "password",
    "passwd",
    "credential",
    "authorization",
    "privatekey",
    "secret",
)


def sanitize_sensitive_text(text: str) -> str:
    """Redact known credential forms from audit and control-state text."""
    if detect_red_zone_secret(text):
        return "[redacted]"
    safe_text = text
    for pattern in _AUDIT_CREDENTIAL_PATTERNS:
        safe_text = pattern.sub("[redacted]", safe_text)
    return safe_text


def sanitize_sensitive_payload(payload: dict[str, object] | None) -> dict[str, object]:
    """Redact financial secrets and credential-shaped fields recursively for audit storage."""
    safe_payload = payload or {}
    financial_secret = detect_red_zone_secret(str(safe_payload))
    if financial_secret:
        return {"redacted": True, "red_zone_secret": financial_secret}

    def sanitize(value: object) -> object:
        if isinstance(value, dict):
            cleaned: dict[str, object] = {}
            for key, nested in value.items():
                normalized_key = re.sub(r"[^a-z0-9]", "", str(key).lower())
                if any(part in normalized_key for part in _AUDIT_SENSITIVE_KEY_PARTS):
                    cleaned[str(key)] = "[redacted]"
                else:
                    cleaned[str(key)] = sanitize(nested)
            return cleaned
        if isinstance(value, list):
            return [sanitize(item) for item in value]
        if isinstance(value, str):
            return sanitize_sensitive_text(value)
        return value

    result = sanitize(safe_payload)
    return result if isinstance(result, dict) else {}


def contains_sensitive_credential(payload: dict[str, object] | None) -> bool:
    """Return whether a payload contains credential-shaped fields or recognized text."""
    def inspect(value: object, key: str = "") -> bool:
        normalized_key = re.sub(r"[^a-z0-9]", "", key.lower())
        if any(part in normalized_key for part in _AUDIT_SENSITIVE_KEY_PARTS):
            return True
        if isinstance(value, dict):
            return any(inspect(nested, str(nested_key)) for nested_key, nested in value.items())
        if isinstance(value, list):
            return any(inspect(item) for item in value)
        return isinstance(value, str) and sanitize_sensitive_text(value) != value

    return inspect(payload or {})


def classify_action(action_type: str) -> str:
    key = action_type.strip().lower()
    if key in RED_ZONE_ACTIONS:
        return RED
    if key in YELLOW_ZONE_ACTIONS:
        return YELLOW
    if key in GREEN_ZONE_ACTIONS:
        return GREEN
    # Fail closed: unknown actions default to RED (never silently auto-approved).
    return RED


def detect_red_zone_secret(text: str) -> str | None:
    if not text:
        return None
    for label, pattern in _SECRET_PATTERNS:
        if pattern.search(text):
            return label
    return None
