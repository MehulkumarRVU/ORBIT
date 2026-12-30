from __future__ import annotations

import uuid

from sqlalchemy import desc, select
from sqlalchemy.orm import Session

from app.intelligence.router import IntelligenceRouter
from app.models.entities import SocialAccount, SocialPost
from app.security.authority import SecurityAuthority
from app.schemas.schemas import (
    SocialAccountCreate,
    SocialGenerateRequest,
    SocialPostCreate,
    SocialPostUpdate,
)


class SocialService:
    def __init__(self, db: Session, router: IntelligenceRouter) -> None:
        self.db = db
        self.router = router
        self.security = SecurityAuthority(db)

    def list_accounts(self) -> list[SocialAccount]:
        return list(self.db.scalars(select(SocialAccount).order_by(desc(SocialAccount.created_at))).all())

    def add_account(self, payload: SocialAccountCreate) -> SocialAccount:
        values = {
            "platform": payload.platform.lower(),
            "handle": payload.handle.strip(),
            "display_name": payload.display_name.strip() or payload.handle.strip(),
            "notes": payload.notes.strip(),
        }
        decision = self.security.authorize(
            "social_draft",
            resource_summary="social_account:new",
            payload=values,
            allow_daily_policy=False,
        )
        if not decision.allowed:
            raise PermissionError(decision.reason)
        acc = SocialAccount(
            platform=values["platform"],
            handle=values["handle"],
            display_name=values["display_name"],
            connection_status="configured_local",
            notes=values["notes"],
        )
        self.db.add(acc)
        self.db.commit()
        self.db.refresh(acc)
        return acc

    def delete_account(self, account_id: str, approval_id: str | None = None) -> bool:
        acc = self.db.get(SocialAccount, account_id)
        if not acc:
            return False
        decision = self.security.authorize_delete("social_account", account_id, approval_id)
        if not decision.allowed:
            raise PermissionError(decision.reason)
        self.db.delete(acc)
        self.db.commit()
        return True

    def list_posts(self, platform: str = "") -> list[SocialPost]:
        stmt = select(SocialPost)
        if platform:
            stmt = stmt.where(SocialPost.platform == platform.lower())
        return list(self.db.scalars(stmt.order_by(desc(SocialPost.updated_at))).all())

    def create_post(self, payload: SocialPostCreate) -> SocialPost:
        post_id = str(uuid.uuid4())
        post = SocialPost(id=post_id, **payload.model_dump())
        post.platform = post.platform.lower()
        decision = self.security.authorize(
            "social_draft",
            resource_summary=f"social_post:{post.id}",
            payload=self._publish_payload(post, post.status),
            allow_daily_policy=False,
        )
        if not decision.allowed:
            raise PermissionError(decision.reason)
        if post.status in {"published", "scheduled"}:
            decision = self.security.authorize(
                "social_publish",
                resource_summary=f"social_post:{post.id}",
                payload=self._publish_payload(post, post.status),
                allow_daily_policy=True,
            )
            if not decision.allowed:
                raise PermissionError(decision.reason)
        self.db.add(post)
        self.db.commit()
        self.db.refresh(post)
        return post

    @staticmethod
    def _publish_payload(
        post: SocialPost,
        status: str,
        updates: dict[str, str] | None = None,
    ) -> dict[str, str]:
        values = updates or {}
        def value(key: str, current: str) -> str:
            replacement = values.get(key)
            return current if replacement is None else replacement

        return {
            "post_id": post.id,
            "platform": value("platform", post.platform).lower(),
            "title": value("title", post.title),
            "content": value("content", post.content),
            "hashtags": value("hashtags", post.hashtags),
            "scheduled_for": value("scheduled_for", post.scheduled_for),
            "status": status,
        }

    def update_post(self, post_id: str, payload: SocialPostUpdate, approval_id: str | None = None) -> SocialPost | None:
        post = self.db.get(SocialPost, post_id)
        if not post:
            return None
        updates = payload.model_dump(exclude_unset=True, exclude_none=True)
        target_status = (payload.status or "").strip().lower()
        future_payload = self._publish_payload(post, target_status or post.status, updates)
        decision = self.security.authorize(
            "social_draft",
            resource_summary=f"social_post:{post.id}",
            payload=future_payload,
            allow_daily_policy=False,
        )
        if not decision.allowed:
            raise PermissionError(decision.reason)
        if target_status in {"approved", "published", "scheduled"}:
            action_type = "social_approve" if target_status == "approved" else "social_publish"
            decision = self.security.authorize(
                action_type,
                resource_summary=f"social_post:{post.id}",
                payload=self._publish_payload(
                    post,
                    target_status,
                    updates,
                ),
                approval_id=approval_id,
                allow_daily_policy=True,
            )
            if not decision.allowed:
                raise PermissionError(decision.reason)
        for k, v in updates.items():
            setattr(post, k, v)
        self.db.commit()
        self.db.refresh(post)
        return post

    def delete_post(self, post_id: str, approval_id: str | None = None) -> bool:
        post = self.db.get(SocialPost, post_id)
        if not post:
            return False
        decision = self.security.authorize_delete("social_post", post_id, approval_id)
        if not decision.allowed:
            raise PermissionError(decision.reason)
        self.db.delete(post)
        self.db.commit()
        return True

    async def generate_post(self, req: SocialGenerateRequest) -> SocialPost:
        decision = self.security.authorize(
            "social_draft",
            resource_summary="social_post:new",
            payload=req.model_dump(),
            allow_daily_policy=False,
        )
        if not decision.allowed:
            raise PermissionError(decision.reason)
        platform = req.platform.lower()
        fallback = (
            f"{req.topic}\n\n"
            "Key takeaways:\n"
            "1. Start small and ship real value early.\n"
            "2. Automate the repetitive steps while keeping humans in control.\n"
            "3. Share your build journey consistently to attract clients.\n\n"
            "What are you building this week? Let's discuss below."
        )
        hashtags = "#AI #Automation #BuildInPublic #Freelancing"
        messages = [
            {
                "role": "system",
                "content": (
                    f"You are a sharp social media strategist writing a {platform} post. "
                    f"Tone: {req.tone}. Language: {req.language}. Hook readers in the first line, keep it crisp and authentic."
                ),
            },
            {"role": "user", "content": f"Topic: {req.topic}"},
        ]
        routed = await self.router.generate_with_offline_fallback(
            messages, fallback_text=fallback, privacy_ceiling="cloud_allowed"
        )
        return self.create_post(
            SocialPostCreate(
                platform=platform,
                title=req.topic[:80],
                content=routed.result.text.strip(),
                hashtags=hashtags,
            )
        )
