from __future__ import annotations

from sqlalchemy import desc, func, select
from sqlalchemy.orm import Session

from app.intelligence.router import IntelligenceRouter
from app.memory.service import MemoryService
from app.models.entities import Conversation, Message
from app.schemas.schemas import ChatRequest, ChatResponse, ConversationOut, MessageOut
from app.security.emergency_stop import is_emergency_stop_phrase, trigger_emergency_stop
from app.security.authority import SecurityAuthority

LANGUAGE_INSTRUCTIONS = {
    "en": "Respond clearly and concisely in English.",
    "hi": "Respond naturally in Hindi (Devanagari script) unless the user asks for code or English terms.",
    "hinglish": "Respond naturally in Hinglish (Hindi written in Latin script mixed with clear English technical terms).",
}


def build_system_prompt(language: str, memory_lines: list[str]) -> str:
    lang_hint = LANGUAGE_INSTRUCTIONS.get(language, LANGUAGE_INSTRUCTIONS["en"])
    base = (
        "You are ORBIT, a capable, calm, proactive personal AI operating system running on Windows 11. "
        "You help with coding, research, desktop workflows, freelancing, emails, social content, and video scripting. "
        "Never claim to have executed a real-world action (sending email, deleting files, publishing posts) unless confirmed by a tool result. "
        f"{lang_hint}"
    )
    if memory_lines:
        base += "\n\nRelevant user memories:\n" + "\n".join(f"- {m}" for m in memory_lines)
    return base


class ConversationService:
    def __init__(self, db: Session, router: IntelligenceRouter) -> None:
        self.db = db
        self.router = router
        self.memory_service = MemoryService(db)
        self.security = SecurityAuthority(db)

    def list_conversations(self, limit: int = 50) -> list[ConversationOut]:
        stmt = (
            select(Conversation, func.count(Message.id))
            .outerjoin(Message, Message.conversation_id == Conversation.id)
            .group_by(Conversation.id)
            .order_by(desc(Conversation.updated_at))
            .limit(limit)
        )
        rows = self.db.execute(stmt).all()
        return [
            ConversationOut(
                id=conv.id,
                title=conv.title,
                language=conv.language,
                created_at=conv.created_at,
                updated_at=conv.updated_at,
                message_count=int(count),
            )
            for conv, count in rows
        ]

    def get_conversation(self, conversation_id: str) -> Conversation | None:
        return self.db.get(Conversation, conversation_id)

    def delete_conversation(self, conversation_id: str, approval_id: str | None = None) -> bool:
        conv = self.db.get(Conversation, conversation_id)
        if not conv:
            return False
        decision = self.security.authorize_delete("conversation", conversation_id, approval_id)
        if not decision.allowed:
            raise PermissionError(decision.reason)
        self.db.delete(conv)
        self.db.commit()
        return True

    async def chat(self, req: ChatRequest) -> ChatResponse:
        if not is_emergency_stop_phrase(req.message):
            decision = self.security.authorize(
                "chat",
                resource_summary=f"conversation:{req.conversation_id or 'new'}",
                payload={"message": req.message},
                allow_daily_policy=False,
            )
            if not decision.allowed:
                raise PermissionError(decision.reason)

        conv: Conversation | None = None
        if req.conversation_id:
            conv = self.db.get(Conversation, req.conversation_id)

        if conv is None:
            title = req.message.strip().splitlines()[0][:64] or "New Conversation"
            conv = Conversation(title=title, language=req.language)
            self.db.add(conv)
            self.db.commit()
            self.db.refresh(conv)

        user_msg = Message(
            conversation_id=conv.id,
            role="user",
            content=req.message.strip(),
            provider="user",
            model="",
            latency_ms=0,
        )
        self.db.add(user_msg)
        self.db.commit()
        self.db.refresh(user_msg)

        # Emergency Stop phrase intercepts BEFORE any LLM call or agent action.
        if is_emergency_stop_phrase(req.message):
            _state, cancelled_tasks, cancelled_approvals, _audit = trigger_emergency_stop(
                self.db,
                reason="Triggered via command phrase: ORBIT, stop all operations.",
                triggered_by="owner_chat",
            )
            stop_reply = (
                "EMERGENCY STOP ACTIVATED. All operations are paused. "
                f"Cancelled {cancelled_tasks} queued agent task(s) and {cancelled_approvals} pending approval(s). "
                "Audit logs and conversation history have been preserved."
            )
            assistant_msg = Message(
                conversation_id=conv.id,
                role="assistant",
                content=stop_reply,
                provider="security_authority",
                model="emergency-stop",
                latency_ms=0,
            )
            self.db.add(assistant_msg)
            self.db.commit()
            self.db.refresh(assistant_msg)
            self.db.refresh(conv)
            return ChatResponse(
                conversation_id=conv.id,
                user_message=MessageOut.model_validate(user_msg),
                assistant_message=MessageOut.model_validate(assistant_msg),
                provider_used="security_authority",
                model_used="emergency-stop",
                fallback_used=False,
                latency_ms=0,
                memories_used=0,
            )

        # Pull relevant memories (local-only context)
        memory_lines: list[str] = []
        if req.include_memory:
            memories = self.memory_service.retrieve_relevant(req.message, limit=5)
            memory_lines = [f"[{m.memory_type}] {m.content}" for m in memories]

        history = list(
            self.db.scalars(
                select(Message)
                .where(Message.conversation_id == conv.id)
                .order_by(Message.created_at)
            ).all()
        )[-12:]

        llm_messages: list[dict[str, str]] = [
            {"role": "system", "content": build_system_prompt(req.language, memory_lines)}
        ]
        for msg in history:
            if msg.role in {"user", "assistant"}:
                llm_messages.append({"role": msg.role, "content": msg.content})

        routed = await self.router.generate_with_offline_fallback(
            llm_messages,
            fallback_text=(
                "ORBIT core is online, but no AI inference provider responded just now. "
                "Start Ollama (`ollama serve`) or configure a cloud key in `backend/.env` to enable live AI replies."
            ),
            preference=req.preference,
            model=req.model,
            is_private=req.is_private,
        )

        assistant_msg = Message(
            conversation_id=conv.id,
            role="assistant",
            content=routed.result.text,
            provider=routed.result.provider,
            model=routed.result.model,
            latency_ms=routed.result.latency_ms,
        )
        self.db.add(assistant_msg)
        self.db.commit()
        self.db.refresh(assistant_msg)
        self.db.refresh(conv)

        return ChatResponse(
            conversation_id=conv.id,
            user_message=MessageOut.model_validate(user_msg),
            assistant_message=MessageOut.model_validate(assistant_msg),
            provider_used=routed.result.provider,
            model_used=routed.result.model,
            fallback_used=routed.fallback_used,
            latency_ms=routed.result.latency_ms,
            memories_used=len(memory_lines),
        )
