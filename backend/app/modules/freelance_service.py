from __future__ import annotations

from sqlalchemy import desc, select
from sqlalchemy.orm import Session

from app.intelligence.router import IntelligenceRouter
from app.models.entities import FreelanceLead, IncomeEntry
from app.schemas.schemas import IncomeCreate, LeadCreate, LeadUpdate, ProposalRequest
from app.security.authority import SecurityAuthority


class FreelanceService:
    def __init__(self, db: Session, router: IntelligenceRouter) -> None:
        self.db = db
        self.router = router
        self.security = SecurityAuthority(db)

    def list_leads(self, status: str = "") -> list[FreelanceLead]:
        stmt = select(FreelanceLead)
        if status:
            stmt = stmt.where(FreelanceLead.status == status)
        return list(self.db.scalars(stmt.order_by(desc(FreelanceLead.score), desc(FreelanceLead.updated_at))).all())

    def get_lead(self, lead_id: str) -> FreelanceLead | None:
        return self.db.get(FreelanceLead, lead_id)

    def create_lead(self, payload: LeadCreate) -> FreelanceLead:
        values = payload.model_dump()
        decision = self.security.authorize(
            "freelance_write",
            resource_summary="freelance_lead:new",
            payload=values,
            allow_daily_policy=False,
        )
        if not decision.allowed:
            raise PermissionError(decision.reason)
        lead = FreelanceLead(**values)
        self.db.add(lead)
        self.db.commit()
        self.db.refresh(lead)
        return lead

    def update_lead(self, lead_id: str, payload: LeadUpdate) -> FreelanceLead | None:
        lead = self.get_lead(lead_id)
        if not lead:
            return None
        updates = payload.model_dump(exclude_unset=True, exclude_none=True)
        decision = self.security.authorize(
            "freelance_write",
            resource_summary=f"freelance_lead:{lead_id}",
            payload=updates,
            allow_daily_policy=False,
        )
        if not decision.allowed:
            raise PermissionError(decision.reason)
        for k, v in updates.items():
            setattr(lead, k, v)
        self.db.commit()
        self.db.refresh(lead)
        return lead

    def delete_lead(self, lead_id: str, approval_id: str | None = None) -> bool:
        lead = self.get_lead(lead_id)
        if not lead:
            return False
        decision = self.security.authorize_delete("freelance_lead", lead_id, approval_id)
        if not decision.allowed:
            raise PermissionError(decision.reason)
        self.db.delete(lead)
        self.db.commit()
        return True

    async def generate_proposal(self, req: ProposalRequest) -> dict:
        decision = self.security.authorize(
            "proposal_draft",
            resource_summary=f"lead:{req.lead_id}" if req.lead_id else "proposal:new",
            payload=req.model_dump(),
            allow_daily_policy=False,
        )
        if not decision.allowed:
            raise PermissionError(decision.reason)
        budget_str = f"₹{req.budget_inr:,.0f}" if req.budget_inr > 0 else "To be finalized after discovery call"
        fallback = (
            f"Proposal: {req.project_title}\n"
            f"Prepared for: {req.client_name or 'Valued Client'}\n\n"
            "1. Understanding Your Goal\n"
            f"You're looking to deliver '{req.project_title}' reliably, quickly, and with clean maintainability.\n\n"
            "2. Proposed Approach\n"
            "- Milestone 1: Scope alignment, architecture & clickable prototype.\n"
            "- Milestone 2: Core build, integrations & automated testing.\n"
            "- Milestone 3: Polish, deployment & handoff documentation.\n\n"
            f"3. Relevant Skills\n{req.skills}\n\n"
            f"4. Estimated Investment\n{budget_str}\n\n"
            "5. Next Step\nLet's schedule a 15-minute call to confirm timeline and kick off Milestone 1."
        )
        messages = [
            {
                "role": "system",
                "content": (
                    "You are a senior freelance consultant writing a crisp, high-converting, honest project proposal. "
                    "Use clear sections: Summary, Approach & Milestones, Timeline, Investment, Next Step."
                ),
            },
            {
                "role": "user",
                "content": (
                    f"Client: {req.client_name or 'Prospective Client'}\n"
                    f"Project: {req.project_title}\n"
                    f"Budget: {budget_str}\n"
                    f"Skills: {req.skills}\n"
                    f"Notes: {req.notes}"
                ),
            },
        ]
        routed = await self.router.generate_with_offline_fallback(
            messages, fallback_text=fallback, privacy_ceiling="cloud_allowed"
        )
        text = routed.result.text
        output_decision = self.security.authorize(
            "proposal_draft",
            resource_summary=f"lead:{req.lead_id}" if req.lead_id else "proposal:new",
            payload={"proposal": text},
            allow_daily_policy=False,
        )
        if not output_decision.allowed:
            raise PermissionError(output_decision.reason)

        if req.lead_id:
            lead = self.get_lead(req.lead_id)
            if lead:
                lead.proposal_text = text
                self.db.commit()
                self.db.refresh(lead)

        return {"proposal": text, "provider": routed.result.provider, "model": routed.result.model}

    def list_income(self) -> list[IncomeEntry]:
        return list(self.db.scalars(select(IncomeEntry).order_by(desc(IncomeEntry.recorded_at))).all())

    def add_income(self, payload: IncomeCreate) -> IncomeEntry:
        values = payload.model_dump()
        decision = self.security.authorize(
            "income_record",
            resource_summary="income_entry:new",
            payload=values,
            allow_daily_policy=False,
        )
        if not decision.allowed:
            raise PermissionError(decision.reason)
        entry = IncomeEntry(**values)
        self.db.add(entry)
        self.db.commit()
        self.db.refresh(entry)
        return entry

    def delete_income(self, entry_id: str, approval_id: str | None = None) -> bool:
        entry = self.db.get(IncomeEntry, entry_id)
        if not entry:
            return False
        decision = self.security.authorize_delete("income_entry", entry_id, approval_id)
        if not decision.allowed:
            raise PermissionError(decision.reason)
        self.db.delete(entry)
        self.db.commit()
        return True
