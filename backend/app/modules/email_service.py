from __future__ import annotations

import smtplib
from email.message import EmailMessage

from sqlalchemy import desc, select
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.intelligence.router import IntelligenceRouter
from app.models.entities import EmailDraft
from app.schemas.schemas import EmailDraftCreate, EmailDraftUpdate, EmailGenerateRequest
from app.security.authority import SecurityAuthority


class EmailService:
    def __init__(self, db: Session, router: IntelligenceRouter) -> None:
        self.db = db
        self.router = router
        self.settings = get_settings()
        self.security = SecurityAuthority(db)

    def list_drafts(self, status: str = "") -> list[EmailDraft]:
        stmt = select(EmailDraft)
        if status:
            stmt = stmt.where(EmailDraft.status == status)
        return list(self.db.scalars(stmt.order_by(desc(EmailDraft.updated_at))).all())

    def get_draft(self, draft_id: str) -> EmailDraft | None:
        return self.db.get(EmailDraft, draft_id)

    def create_draft(self, payload: EmailDraftCreate) -> EmailDraft:
        values = payload.model_dump()
        decision = self.security.authorize(
            "email_draft",
            resource_summary="email:new",
            payload=values,
            allow_daily_policy=False,
        )
        if not decision.allowed:
            raise PermissionError(decision.reason)
        draft = EmailDraft(**values)
        self.db.add(draft)
        self.db.commit()
        self.db.refresh(draft)
        return draft

    def update_draft(self, draft_id: str, payload: EmailDraftUpdate) -> EmailDraft | None:
        draft = self.get_draft(draft_id)
        if not draft:
            return None
        updates = payload.model_dump(exclude_unset=True, exclude_none=True)
        requested_status = updates.get("status")
        if requested_status in {"approved", "sent"} and requested_status != draft.status:
            raise PermissionError("Email status transitions must use the SecurityAuthority approval/send lifecycle.")
        values = {
            "to_address": updates.get("to_address", draft.to_address),
            "subject": updates.get("subject", draft.subject),
            "body": updates.get("body", draft.body),
            "tone": updates.get("tone", draft.tone),
            "category": updates.get("category", draft.category),
            "status": updates.get("status", draft.status),
        }
        decision = self.security.authorize(
            "email_draft",
            resource_summary=f"email:{draft.id}",
            payload=values,
            allow_daily_policy=False,
        )
        if not decision.allowed:
            raise PermissionError(decision.reason)
        for k, v in updates.items():
            setattr(draft, k, v)
        self.db.commit()
        self.db.refresh(draft)
        return draft

    def delete_draft(self, draft_id: str, approval_id: str | None = None) -> bool:
        draft = self.get_draft(draft_id)
        if not draft:
            return False
        decision = self.security.authorize_delete("email_draft", draft_id, approval_id)
        if not decision.allowed:
            raise PermissionError(decision.reason)
        self.db.delete(draft)
        self.db.commit()
        return True

    async def generate_draft(self, req: EmailGenerateRequest) -> EmailDraft:
        decision = self.security.authorize(
            "email_draft",
            resource_summary="email:new",
            payload=req.model_dump(),
            allow_daily_policy=False,
        )
        if not decision.allowed:
            raise PermissionError(decision.reason)
        greeting = f"Hi {req.recipient_name}," if req.recipient_name.strip() else "Hi there,"
        fallback = (
            f"Subject: Regarding {req.purpose[:60]}\n\n"
            f"{greeting}\n\n"
            f"I'm reaching out regarding {req.purpose}. "
            f"{req.context.strip()}\n\n"
            "Would you be open to a quick 15-minute chat this week to explore how I can help?\n\n"
            "Best regards,\n"
            "Sent via ORBIT Draft Assistant"
        )
        messages = [
            {
                "role": "system",
                "content": (
                    f"You are an expert email writer. Tone: {req.tone}. Category: {req.category}. "
                    f"Language: {req.language}. Output first line as 'Subject: ...', then blank line, then email body."
                ),
            },
            {
                "role": "user",
                "content": (
                    f"Recipient: {req.recipient_name or req.to_address or 'Client'}\n"
                    f"Purpose: {req.purpose}\n"
                    f"Extra context: {req.context}"
                ),
            },
        ]
        routed = await self.router.generate_with_offline_fallback(
            messages, fallback_text=fallback, privacy_ceiling="cloud_allowed"
        )
        raw = routed.result.text.strip()

        subject = f"Re: {req.purpose[:60]}"
        body = raw
        if raw.lower().startswith("subject:"):
            lines = raw.splitlines()
            subject = lines[0].split(":", 1)[1].strip() or subject
            body = "\n".join(lines[1:]).lstrip()

        return self.create_draft(
            EmailDraftCreate(
                to_address=req.to_address,
                subject=subject,
                body=body,
                tone=req.tone,
                category=req.category,
            )
        )

    def approve_and_optionally_send(
        self,
        draft_id: str,
        attempt_smtp: bool = False,
        approval_id: str | None = None,
    ) -> tuple[EmailDraft | None, str]:
        draft = self.get_draft(draft_id)
        if not draft:
            return None, "Draft not found"

        action_type = "email_send" if attempt_smtp else "email_approve"
        decision = self.security.authorize(
            action_type,
            resource_summary=f"email:{draft.id}",
            payload={
                "draft_id": draft.id,
                "to_address": draft.to_address,
                "subject": draft.subject,
                "body": draft.body,
                "from_address": self.settings.smtp_from,
            },
            approval_id=approval_id,
            allow_daily_policy=attempt_smtp,
        )
        if not decision.allowed:
            return draft, f"Email action blocked by SecurityAuthority: {decision.reason}"

        draft.status = "approved"
        note = "Draft approved and queued locally. Configure SMTP in backend/.env to enable real delivery."

        if attempt_smtp and self.settings.smtp_host and self.settings.smtp_from and draft.to_address:
            try:
                msg = EmailMessage()
                msg["Subject"] = draft.subject
                msg["From"] = self.settings.smtp_from
                msg["To"] = draft.to_address
                msg.set_content(draft.body)
                with smtplib.SMTP(self.settings.smtp_host, self.settings.smtp_port, timeout=15) as server:
                    server.starttls()
                    if self.settings.smtp_username and self.settings.smtp_password:
                        server.login(self.settings.smtp_username, self.settings.smtp_password)
                    server.send_message(msg)
                draft.status = "sent"
                note = f"Email delivered via SMTP to {draft.to_address}."
            except Exception as exc:
                note = f"Approved locally, SMTP delivery failed: {exc}"

        self.db.commit()
        self.db.refresh(draft)
        return draft, note
