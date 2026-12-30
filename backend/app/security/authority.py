from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any

from sqlalchemy.orm import Session

from app.models.entities import ToolExecution
from app.security.approvals import try_consume_daily_policy, verify_and_consume_approval
from app.security.emergency_stop import is_emergency_stopped
from app.security.zones import (
    GREEN,
    RED,
    YELLOW,
    classify_action,
    contains_sensitive_credential,
    detect_red_zone_secret,
    sanitize_sensitive_payload,
    sanitize_sensitive_text,
)


@dataclass(slots=True)
class SecurityDecision:
    allowed: bool
    zone: str
    reason: str
    approval_status: str  # auto | approved | policy | denied | pending | stopped
    audit_log_id: str | None = None


class SecurityAuthority:
    """Single central authorization authority for ALL ORBIT agents, tools, and services."""

    def __init__(self, db: Session) -> None:
        self.db = db

    def assert_not_stopped(self) -> tuple[bool, str]:
        if is_emergency_stopped(self.db):
            return False, "Emergency Stop is active. All operations are paused until explicitly resumed by owner."
        return True, "active"

    @staticmethod
    def zone_for(action_type: str) -> str:
        return classify_action(action_type)

    def requires_approval(self, action_type: str) -> bool:
        return self.zone_for(action_type) == YELLOW

    @staticmethod
    def sanitize_audit_payload(payload: dict[str, Any] | None) -> dict[str, Any]:
        return sanitize_sensitive_payload(payload)

    @staticmethod
    def sanitize_audit_text(value: str) -> str:
        return sanitize_sensitive_text(value)

    def authorize_approval_request(
        self,
        action_type: str,
        resource_summary: str,
        payload: dict[str, Any] | None,
        approval_context: dict[str, str | int] | None = None,
    ) -> SecurityDecision:
        request_gate = self.authorize(
            "approval_request",
            resource_summary=resource_summary,
            payload=payload,
            allow_daily_policy=False,
            approval_context=approval_context,
        )
        if not request_gate.allowed:
            return request_gate

        if contains_sensitive_credential(payload) or sanitize_sensitive_text(resource_summary) != resource_summary:
            reason = "Approval payloads and resource summaries cannot contain credential material."
            audit = self._audit(action_type, resource_summary, payload, "denied", "blocked", reason)
            return SecurityDecision(False, self.zone_for(action_type), reason, "denied", audit.id)

        zone = self.zone_for(action_type)
        if zone != YELLOW:
            reason = f"Approval requests are only valid for Yellow Zone actions (got '{action_type}' -> {zone})."
            audit = self._audit(action_type, resource_summary, payload, "denied", "blocked", reason)
            return SecurityDecision(False, zone, reason, "denied", audit.id)
        return SecurityDecision(True, zone, "Approval request accepted.", "pending")

    def authorize_policy_update(
        self,
        action_type: str,
        resource_summary: str,
        payload: dict[str, Any] | None,
    ) -> SecurityDecision:
        update_gate = self.authorize(
            "policy_update",
            resource_summary=resource_summary,
            payload=payload,
            allow_daily_policy=False,
        )
        if not update_gate.allowed:
            return update_gate

        zone = self.zone_for(action_type)
        if zone != YELLOW:
            reason = f"Daily policies are only valid for Yellow Zone actions (got '{action_type}' -> {zone})."
            audit = self._audit(action_type, resource_summary, payload, "denied", "blocked", reason)
            return SecurityDecision(False, zone, reason, "denied", audit.id)
        return SecurityDecision(True, zone, "Daily policy update accepted.", "policy")

    def _audit(
        self,
        action_type: str,
        resource_summary: str,
        payload: dict[str, Any] | None,
        approval_status: str,
        execution_status: str,
        reason: str,
    ) -> ToolExecution:
        serialized_payload = json.dumps(payload or {}, default=str)
        sensitive_label = detect_red_zone_secret(
            f"{action_type} {resource_summary} {serialized_payload} {reason}"
        )
        safe_action = self.sanitize_audit_text(action_type)
        safe_resource = self.sanitize_audit_text(resource_summary)
        safe_payload = self.sanitize_audit_payload(payload)
        safe_reason = "[redacted security event]" if sensitive_label else self.sanitize_audit_text(reason)
        entry = ToolExecution(
            tool_name=f"policy:{safe_action}",
            input_json=json.dumps({"resource": safe_resource, "payload": safe_payload}, default=str),
            output_json=json.dumps({"reason": safe_reason}),
            approval_status=approval_status,
            execution_status=execution_status,
        )
        self.db.add(entry)
        self.db.commit()
        self.db.refresh(entry)
        return entry

    def authorize(
        self,
        action_type: str,
        resource_summary: str = "",
        payload: dict[str, Any] | None = None,
        approval_id: str | None = None,
        allow_daily_policy: bool = True,
        audit_on_allow: bool = False,
        approval_context: dict[str, str | int] | None = None,
    ) -> SecurityDecision:
        norm_action = action_type.strip().lower()
        zone = classify_action(norm_action)

        # 1. Global Emergency Stop ALWAYS wins (even for Green Zone or approved actions).
        ok, stop_reason = self.assert_not_stopped()
        if not ok:
            audit = self._audit(norm_action, resource_summary, payload, "stopped", "blocked", stop_reason)
            return SecurityDecision(
                allowed=False,
                zone=zone,
                reason=stop_reason,
                approval_status="stopped",
                audit_log_id=audit.id,
            )

        secret_kind = detect_red_zone_secret(
            f"{norm_action} {resource_summary} {json.dumps(payload or {}, default=str)}"
        )
        if secret_kind:
            reason = f"Red Zone block: sensitive credential pattern ({secret_kind}) is not permitted."
            audit = self._audit(
                norm_action,
                resource_summary,
                {"red_zone_secret": secret_kind},
                "denied",
                "blocked",
                reason,
            )
            return SecurityDecision(
                allowed=False,
                zone=RED,
                reason=reason,
                approval_status="denied",
                audit_log_id=audit.id,
            )

        # 2. Red Zone is ALWAYS denied (even with approval_id or policy).
        if zone == RED:
            reason = f"Red Zone action '{norm_action}' is strictly prohibited by ORBIT SecurityAuthority."
            audit = self._audit(norm_action, resource_summary, payload, "denied", "blocked", reason)
            return SecurityDecision(
                allowed=False,
                zone=RED,
                reason=reason,
                approval_status="denied",
                audit_log_id=audit.id,
            )

        # 3. Green Zone auto-allowed while system is active.
        if zone == GREEN:
            audit_id = None
            if audit_on_allow:
                audit_id = self._audit(
                    norm_action, resource_summary, payload, "auto", "success", "Allowed (Green Zone)."
                ).id
            return SecurityDecision(
                allowed=True,
                zone=GREEN,
                reason="Allowed (Green Zone).",
                approval_status="auto",
                audit_log_id=audit_id,
            )

        # 4. Yellow Zone: check exact-action server-side ApprovalRequest first.
        if approval_id:
            valid, msg = verify_and_consume_approval(
                self.db,
                approval_id=approval_id,
                action_type=norm_action,
                resource_summary=resource_summary,
                payload=payload,
                approval_context=approval_context,
            )
            if valid:
                audit = self._audit(norm_action, resource_summary, payload, "approved", "success", msg)
                return SecurityDecision(
                    allowed=True,
                    zone=YELLOW,
                    reason=msg,
                    approval_status="approved",
                    audit_log_id=audit.id,
                )
            audit = self._audit(norm_action, resource_summary, payload, "denied", "blocked", msg)
            return SecurityDecision(
                allowed=False,
                zone=YELLOW,
                reason=msg,
                approval_status="denied",
                audit_log_id=audit.id,
            )

        # 5. Yellow Zone: fall back only to an explicitly enabled, atomically enforced daily policy limit.
        if allow_daily_policy:
            allowed_policy, policy_msg = try_consume_daily_policy(self.db, norm_action)
            if allowed_policy:
                audit = self._audit(norm_action, resource_summary, payload, "policy", "success", policy_msg)
                return SecurityDecision(
                    allowed=True,
                    zone=YELLOW,
                    reason=policy_msg,
                    approval_status="policy",
                    audit_log_id=audit.id,
                )

        reason = (
            f"Yellow Zone action '{norm_action}' requires a valid server-side approval_id "
            "bound to this exact action and payload (or an active daily policy limit)."
        )
        audit = self._audit(norm_action, resource_summary, payload, "pending", "blocked", reason)
        return SecurityDecision(
            allowed=False,
            zone=YELLOW,
            reason=reason,
            approval_status="pending",
            audit_log_id=audit.id,
        )

    def authorize_delete(
        self,
        resource_type: str,
        resource_id: str,
        approval_id: str | None = None,
    ) -> SecurityDecision:
        normalized_type = resource_type.strip().lower()
        normalized_id = resource_id.strip()
        return self.authorize(
            "permanent_delete",
            resource_summary=f"{normalized_type}:{normalized_id}",
            payload={"entity_type": normalized_type, "entity_id": normalized_id},
            approval_id=approval_id,
            allow_daily_policy=False,
        )
