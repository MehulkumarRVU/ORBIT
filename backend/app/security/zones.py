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
