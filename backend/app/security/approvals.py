from __future__ import annotations

import hashlib
import hmac
import json
from datetime import datetime, timedelta, timezone
from typing import Any

from sqlalchemy import desc, select, update
from sqlalchemy.orm import Session

from app.models.entities import ApprovalRequest, DailyPolicyLimit
from app.security.zones import classify_action, sanitize_sensitive_text


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _today_utc() -> str:
    return _utcnow().strftime("%Y-%m-%d")


def _as_utc(dt: datetime) -> datetime:
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def canonicalize_payload(payload: dict[str, Any] | None) -> str:
    return json.dumps(payload or {}, sort_keys=True, separators=(",", ":"), default=str)


def compute_action_hash(action_type: str, resource_summary: str, payload: dict[str, Any] | None) -> str:
    raw = f"{action_type.strip().lower()}:{resource_summary.strip()}:{canonicalize_payload(payload)}"
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def compute_bound_action_hash(
    action_type: str,
    resource_summary: str,
    payload: dict[str, Any] | None,
    *,
    owner_id: str,
    agent_task_id: str,
    agent_step_id: int,
) -> str:
    raw = (
        f"{compute_action_hash(action_type, resource_summary, payload)}:"
        f"{owner_id}:{agent_task_id}:{agent_step_id}"
    )
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def create_approval_request(
    db: Session,
    action_type: str,
    resource_summary: str,
    payload: dict[str, Any] | None,
    requested_by: str = "system",
    ttl_minutes: int = 30,
    owner_id: str = "owner",
    agent_task_id: str | None = None,
    agent_step_id: int | None = None,
) -> ApprovalRequest:
    zone = classify_action(action_type)

    norm_action = action_type.strip().lower()
    norm_resource = resource_summary.strip()[:300]
    canonical = canonicalize_payload(payload)
    if (agent_task_id is None) != (agent_step_id is None):
        raise ValueError("Agent task and step bindings must be provided together.")
    action_hash = (
        compute_bound_action_hash(
            norm_action,
            norm_resource,
            payload,
            owner_id=owner_id,
            agent_task_id=agent_task_id,
            agent_step_id=agent_step_id,
        )
        if agent_task_id is not None and agent_step_id is not None
        else compute_action_hash(norm_action, norm_resource, payload)
    )
    expires_at = _utcnow() + timedelta(minutes=max(1, min(ttl_minutes, 1440)))

    req = ApprovalRequest(
        action_type=norm_action,
        zone=zone,
        resource_summary=norm_resource,
        payload_json=canonical,
        action_hash=action_hash,
        status="pending",
        requested_by=requested_by.strip()[:120],
        owner_id=owner_id,
        agent_task_id=agent_task_id,
        agent_step_id=agent_step_id,
        expires_at=expires_at,
    )
    db.add(req)
    db.commit()
    db.refresh(req)
    return req


def list_approvals(db: Session, status: str = "", owner_id: str = "owner") -> list[ApprovalRequest]:
    stmt = select(ApprovalRequest).where(ApprovalRequest.owner_id == owner_id)
    if status:
        stmt = stmt.where(ApprovalRequest.status == status)
    return list(db.scalars(stmt.order_by(desc(ApprovalRequest.created_at)).limit(100)).all())


def decide_approval(
    db: Session,
    approval_id: str,
    approve: bool,
    decision_note: str = "",
    owner_id: str = "owner",
) -> ApprovalRequest | None:
    req = db.scalar(select(ApprovalRequest).where(
        ApprovalRequest.id == approval_id,
        ApprovalRequest.owner_id == owner_id,
    ).execution_options(populate_existing=True))
    if req is None:
        return None
    if req.status != "pending":
        return req

    now = _utcnow()
    if _as_utc(req.expires_at) <= now:
        db.execute(
            update(ApprovalRequest)
            .where(ApprovalRequest.id == approval_id, ApprovalRequest.status == "pending")
            .values(status="expired", decision_note="Approval expired before decision.")
        )
        db.commit()
        return db.get(ApprovalRequest, approval_id, populate_existing=True)

    result = db.execute(
        update(ApprovalRequest)
        .where(
            ApprovalRequest.id == approval_id,
            ApprovalRequest.status == "pending",
            ApprovalRequest.expires_at > now,
        )
        .values(
            status="approved" if approve else "denied",
            decision_note=sanitize_sensitive_text(decision_note.strip()[:500]),
            decided_at=now,
        )
        .execution_options(synchronize_session=False)
    )
    db.commit()
    decided = db.get(ApprovalRequest, approval_id, populate_existing=True)
    if (result.rowcount or 0) != 1 and decided is not None and decided.status == "pending":
        if _as_utc(decided.expires_at) <= _utcnow():
            db.execute(
                update(ApprovalRequest)
                .where(ApprovalRequest.id == approval_id, ApprovalRequest.status == "pending")
                .values(status="expired", decision_note="Approval expired before decision.")
            )
            db.commit()
            return db.get(ApprovalRequest, approval_id, populate_existing=True)
    return decided


def verify_and_consume_approval(
    db: Session,
    approval_id: str,
    action_type: str,
    resource_summary: str,
    payload: dict[str, Any] | None,
    approval_context: dict[str, str | int] | None = None,
) -> tuple[bool, str]:
    """Verify exact action/resource/payload binding and atomically consume (single-use)."""
    req = db.get(ApprovalRequest, approval_id, populate_existing=True)
    if req is None:
        return False, "Approval request not found."

    if req.status == "consumed":
        return False, "Approval has already been used (replay blocked)."
    if req.status != "approved":
        return False, f"Approval is not approved (current status: {req.status})."
    if _as_utc(req.expires_at) <= _utcnow():
        req.status = "expired"
        db.commit()
        return False, "Approval has expired."

    norm_action = action_type.strip().lower()
    norm_resource = resource_summary.strip()[:300]
    canonical_payload = canonicalize_payload(payload)
    if req.action_type != norm_action:
        return False, f"Approval action mismatch (expected '{req.action_type}', got '{norm_action}')."
    if req.resource_summary != norm_resource:
        return False, "Approval resource mismatch."
    if req.payload_json != canonical_payload:
        return False, "Approval payload mismatch."

    bound_task_id = req.agent_task_id
    bound_step_id = req.agent_step_id
    if approval_context is None:
        if bound_task_id is not None or bound_step_id is not None:
            return False, "Task-bound approval cannot be used outside its agent task step."
        expected_hash = compute_action_hash(norm_action, norm_resource, payload)
    else:
        owner_id = approval_context.get("owner_id")
        task_id = approval_context.get("agent_task_id")
        step_id = approval_context.get("agent_step_id")
        if (
            not isinstance(owner_id, str)
            or not isinstance(task_id, str)
            or not isinstance(step_id, int)
            or req.owner_id != owner_id
            or bound_task_id != task_id
            or bound_step_id != step_id
        ):
            return False, "Approval owner, task, or step binding mismatch."
        expected_hash = compute_bound_action_hash(
            norm_action,
            norm_resource,
            payload,
            owner_id=owner_id,
            agent_task_id=task_id,
            agent_step_id=step_id,
        )

    if not hmac.compare_digest(req.action_hash, expected_hash):
        return False, "Approval payload/resource hash mismatch (tampering or mismatched action blocked)."

    now = _utcnow()
    # Atomic single-use transition prevents concurrent replay attacks.
    result = db.execute(
        update(ApprovalRequest)
        .where(
            ApprovalRequest.id == approval_id,
            ApprovalRequest.status == "approved",
            ApprovalRequest.expires_at > now,
        )
        .values(status="consumed", consumed_at=now)
        .execution_options(synchronize_session=False)
    )
    db.commit()
    if (result.rowcount or 0) != 1:
        db.rollback()
        return False, "Approval was already consumed concurrently (replay blocked)."
    return True, "Approved and consumed for exact bound action."


def list_daily_policies(db: Session) -> list[DailyPolicyLimit]:
    return list(db.scalars(select(DailyPolicyLimit).order_by(DailyPolicyLimit.action_type)).all())


def upsert_daily_policy(
    db: Session,
    action_type: str,
    max_per_day: int,
    enabled: bool,
    notes: str = "",
) -> DailyPolicyLimit:
    norm_action = action_type.strip().lower()

    today = _today_utc()
    policy = db.scalar(select(DailyPolicyLimit).where(DailyPolicyLimit.action_type == norm_action))
    if policy is None:
        policy = DailyPolicyLimit(
            action_type=norm_action,
            max_per_day=max_per_day,
            used_today=0,
            quota_date=today,
            enabled=enabled,
            notes=notes.strip()[:500],
        )
        db.add(policy)
    else:
        if policy.quota_date != today:
            policy.used_today = 0
            policy.quota_date = today
        policy.max_per_day = max_per_day
        policy.enabled = enabled
        policy.notes = notes.strip()[:500]
    db.commit()
    db.refresh(policy)
    return policy


def try_consume_daily_policy(db: Session, action_type: str, quota_date: str | None = None) -> tuple[bool, str]:
    """Atomically reset date (if rolled over) and increment quota if under max_per_day."""
    norm_action = action_type.strip().lower()
    today = quota_date or _today_utc()

    policy = db.scalar(select(DailyPolicyLimit).where(DailyPolicyLimit.action_type == norm_action))
    if policy is None or not policy.enabled:
        return False, "No active daily policy limit for this action."

    # Atomic date rollover (only resets if quota_date != today).
    db.execute(
        update(DailyPolicyLimit)
        .where(DailyPolicyLimit.action_type == norm_action, DailyPolicyLimit.quota_date != today)
        .values(quota_date=today, used_today=0, updated_at=_utcnow())
    )
    # Atomic conditional increment guarantees concurrent requests cannot exceed max_per_day.
    inc = db.execute(
        update(DailyPolicyLimit)
        .where(
            DailyPolicyLimit.action_type == norm_action,
            DailyPolicyLimit.enabled.is_(True),
            DailyPolicyLimit.quota_date == today,
            DailyPolicyLimit.used_today < DailyPolicyLimit.max_per_day,
        )
        .values(used_today=DailyPolicyLimit.used_today + 1, updated_at=_utcnow())
    )
    db.commit()

    if (inc.rowcount or 0) == 1:
        return True, f"Authorized under daily policy limit for '{norm_action}'."
    return False, f"Daily policy limit reached for '{norm_action}'."
