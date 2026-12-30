from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime, timezone
from math import log

from sqlalchemy import desc, or_, select
from sqlalchemy.orm import Session

from app.core.text import normalize_unicode_text
from app.models.entities import Conversation, Memory
from app.schemas.schemas import MemoryCreate, MemoryUpdate
from app.security.authority import SecurityAuthority
from app.security.zones import contains_sensitive_credential

_EXPLICIT_MEMORY = re.compile(
    r"^\s*(?:(?:actually|correction|update)[:,]?\s*)?(?:please\s+)?(?:remember(?:\s+that)?|save\s+(?:this|that)\s+to\s+memory|"
    r"save\s+to\s+memory|store\s+in\s+memory)\s*[:,\-]?\s*(?P<content>.+?)\s*[.!]?\s*$",
    re.IGNORECASE,
)
_TOKEN_RE = re.compile(r"[^\W_]+", re.UNICODE)
_STOP_WORDS = frozenset(
    {
        "about", "after", "again", "also", "and", "are", "because", "been", "before", "being",
        "can", "could", "from", "have", "into", "just", "that", "their", "them", "there", "these",
        "they", "this", "those", "through", "under", "very", "what", "when", "where", "which",
        "while", "with", "would", "your", "you", "the", "for", "but", "not", "was", "were", "will",
        "are", "has", "had", "its", "our", "out", "use", "using", "में", "है", "हैं", "का", "की",
        "के", "को", "और", "से", "पर", "यह", "वह", "एक", "भी", "था", "थी", "थे", "मैं", "आप",
        "hai", "hain", "aur", "mein", "ke", "ki", "ka", "ko", "se", "par", "ye", "woh", "ek",
    }
)


@dataclass(slots=True)
class MemoryWriteResult:
    memory: Memory
    created: bool
    changed: bool


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _tokens(text: str) -> set[str]:
    return {
        token.casefold()
        for token in _TOKEN_RE.findall(normalize_unicode_text(text))
        if len(token) > 1 and token.casefold() not in _STOP_WORDS
    }


def _canonical_content(value: str) -> str:
    return " ".join(_TOKEN_RE.findall(normalize_unicode_text(value).casefold()))


def _merge_tags(existing: str, incoming: str) -> str:
    merged: list[str] = []
    seen: set[str] = set()
    for tag in (existing + "," + incoming).split(","):
        normalized = normalize_unicode_text(tag.strip())
        key = normalized.casefold()
        if normalized and key not in seen:
            merged.append(normalized)
            seen.add(key)
    return ", ".join(merged)[:300]


def _classify_explicit_memory(content: str) -> str:
    normalized = content.casefold()
    if re.search(r"\b(?:i prefer|my preference|i like|preferred)\b", normalized):
        return "preference"
    if re.search(r"\b(?:project|building|working on)\b", normalized):
        return "project"
    if re.search(r"\b(?:contact|email for|phone number for)\b", normalized):
        return "contact"
    if re.search(r"\b(?:my goal|goal is|i aim to)\b", normalized):
        return "goal"
    if re.search(r"\b(?:always|never|rule is)\b", normalized):
        return "rule"
    return "fact"


def _memory_key(memory_type: str, content: str) -> str | None:
    normalized = content.casefold()
    keyed_patterns = (
        ("owner_name", r"\b(?:my name is|call me)\b"),
        ("location", r"\b(?:i live in|my location is)\b"),
        ("timezone", r"\b(?:my timezone is|time zone is)\b"),
        ("response_style", r"\b(?:i prefer|my preference is|i like)\b.*\b(?:concise|brief|detailed|short|step-by-step)\b"),
        ("language", r"\b(?:preferred language|i prefer|my preference is)\b.*\b(?:english|hindi|hinglish)\b"),
    )
    for key, pattern in keyed_patterns:
        if re.search(pattern, normalized):
            return key
    if memory_type == "project":
        tokens = _tokens(content)
        if tokens:
            return "project:" + "_".join(sorted(tokens)[:5])[:110]
    return None


def extract_explicit_memory(text: str) -> tuple[str, str, str | None] | None:
    """Extract only content the owner explicitly asks ORBIT to remember."""
    normalized = normalize_unicode_text(text.strip())
    match = _EXPLICIT_MEMORY.match(normalized)
    if not match:
        return None
    content = normalize_unicode_text(match.group("content").strip()).strip(" \t\r\n.,!?;:")
    if not content:
        return None
    memory_type = _classify_explicit_memory(content)
    return memory_type, content, _memory_key(memory_type, content)


class MemoryService:
    def __init__(self, db: Session, owner_id: str = "owner") -> None:
        self.db = db
        self.owner_id = owner_id
        self.security = SecurityAuthority(db)

    def list_memories(self, query: str = "", memory_type: str = "", limit: int = 100) -> list[Memory]:
        stmt = select(Memory).where(Memory.owner_id == self.owner_id)
        if memory_type:
            stmt = stmt.where(Memory.memory_type == memory_type)
        normalized_query = normalize_unicode_text(query.strip())
        if normalized_query:
            like = f"%{normalized_query}%"
            stmt = stmt.where(or_(Memory.content.ilike(like), Memory.tags.ilike(like)))
        stmt = stmt.order_by(desc(Memory.importance), desc(Memory.updated_at)).limit(max(0, limit))
        return list(self.db.scalars(stmt).all())

    def get_memory(self, memory_id: str) -> Memory | None:
        return self.db.scalar(select(Memory).where(Memory.id == memory_id, Memory.owner_id == self.owner_id))

    @staticmethod
    def _assert_safe_content(content: str) -> None:
        if contains_sensitive_credential({"content": content}):
            raise PermissionError("Credential material cannot be stored in persistent memory.")

    def upsert_memory(
        self,
        payload: MemoryCreate,
        *,
        memory_key: str | None = None,
        source_conversation_id: str | None = None,
        source_message_id: str | None = None,
    ) -> MemoryWriteResult:
        content = normalize_unicode_text(payload.content.strip())
        tags = normalize_unicode_text(payload.tags.strip())
        self._assert_safe_content(content)
        if source_conversation_id:
            source_owner = self.db.scalar(select(Conversation.owner_id).where(
                Conversation.id == source_conversation_id
            ))
            if source_owner is not None and source_owner != self.owner_id:
                raise PermissionError("Memory provenance conversation is not owned by this owner.")
        decision = self.security.authorize(
            "memory_write",
            resource_summary="memory:new",
            payload={"content": content},
            allow_daily_policy=False,
        )
        if not decision.allowed:
            raise PermissionError(decision.reason)

        existing: Memory | None = None
        if memory_key:
            existing = self.db.scalar(
                select(Memory).where(
                    Memory.owner_id == self.owner_id,
                    Memory.memory_type == payload.memory_type,
                    Memory.memory_key == memory_key,
                    Memory.is_private.is_(payload.is_private),
                )
            )
        else:
            candidates = self.db.scalars(
                select(Memory).where(
                    Memory.owner_id == self.owner_id,
                    Memory.memory_type == payload.memory_type,
                    Memory.is_private.is_(payload.is_private),
                    Memory.memory_key.is_(None),
                )
            ).all()
            canonical = _canonical_content(content)
            existing = next((item for item in candidates if _canonical_content(item.content) == canonical), None)

        if existing is not None:
            same_content = _canonical_content(existing.content) == _canonical_content(content)
            changed = not same_content
            if changed:
                existing.content = content
            existing.tags = _merge_tags(existing.tags, tags)
            existing.importance = max(existing.importance, payload.importance)
            existing.memory_key = memory_key or existing.memory_key
            if source_conversation_id:
                existing.source_conversation_id = source_conversation_id
            if source_message_id:
                existing.source_message_id = source_message_id
            existing.updated_at = _utcnow()
            self.db.commit()
            self.db.refresh(existing)
            return MemoryWriteResult(existing, created=False, changed=changed)

        item = Memory(
            owner_id=self.owner_id,
            memory_type=payload.memory_type,
            content=content,
            tags=tags,
            importance=payload.importance,
            is_private=payload.is_private,
            memory_key=memory_key,
            source_conversation_id=source_conversation_id,
            source_message_id=source_message_id,
        )
        self.db.add(item)
        self.db.commit()
        self.db.refresh(item)
        return MemoryWriteResult(item, created=True, changed=True)

    def create_memory(self, payload: MemoryCreate) -> Memory:
        """Compatibility helper for callers that only need the stored row."""
        return self.upsert_memory(payload).memory

    def extract_from_user_message(
        self,
        text: str,
        *,
        private_conversation: bool,
        include_memory: bool,
        source_conversation_id: str,
        source_message_id: str,
    ) -> MemoryWriteResult | None:
        if private_conversation or not include_memory:
            return None
        extracted = extract_explicit_memory(text)
        if extracted is None:
            return None
        memory_type, content, memory_key = extracted
        payload = MemoryCreate(memory_type=memory_type, content=content, importance=4, is_private=True)
        return self.upsert_memory(
            payload,
            memory_key=memory_key,
            source_conversation_id=source_conversation_id,
            source_message_id=source_message_id,
        )

    def update_memory(self, memory_id: str, payload: MemoryUpdate) -> Memory | None:
        item = self.get_memory(memory_id)
        if not item:
            return None
        updates = payload.model_dump(exclude_unset=True)
        for field in ("content", "tags"):
            if isinstance(updates.get(field), str):
                updates[field] = normalize_unicode_text(updates[field].strip())
        if isinstance(updates.get("content"), str):
            self._assert_safe_content(updates["content"])
        decision = self.security.authorize(
            "memory_write",
            resource_summary=f"memory:{memory_id}",
            payload=updates,
            allow_daily_policy=False,
        )
        if not decision.allowed:
            raise PermissionError(decision.reason)
        for field, value in updates.items():
            setattr(item, field, value)
        item.updated_at = _utcnow()
        self.db.commit()
        self.db.refresh(item)
        return item

    def delete_memory(self, memory_id: str, approval_id: str | None = None) -> bool:
        item = self.get_memory(memory_id)
        if not item:
            return False
        decision = self.security.authorize_delete("memory", memory_id, approval_id)
        if not decision.allowed:
            raise PermissionError(decision.reason)
        self.db.delete(item)
        self.db.commit()
        return True

    def retrieve_relevant(
        self,
        text: str,
        limit: int = 5,
        include_private: bool = False,
    ) -> list[Memory]:
        query_terms = _tokens(text)
        if not query_terms or limit <= 0:
            return []
        now = _utcnow()
        stmt = select(Memory).where(
            Memory.owner_id == self.owner_id,
            or_(Memory.expires_at.is_(None), Memory.expires_at > now),
        )
        if not include_private:
            stmt = stmt.where(Memory.is_private.is_(False))
        candidates = list(self.db.scalars(stmt).all())
        if not candidates:
            return []

        document_tokens = {
            item.id: _tokens(f"{item.content} {item.tags} {item.memory_type}")
            for item in candidates
        }
        document_frequency = {
            term: sum(term in tokens for tokens in document_tokens.values())
            for term in query_terms
        }
        scored: list[tuple[float, int, datetime, Memory]] = []
        normalized_query = _canonical_content(text)
        for item in candidates:
            terms = document_tokens[item.id]
            matched = query_terms & terms
            if not matched:
                continue
            lexical_score = sum(
                log(1 + (len(candidates) - document_frequency[term] + 0.5) / (document_frequency[term] + 0.5))
                for term in matched
            )
            if normalized_query and normalized_query in _canonical_content(item.content):
                lexical_score += 2.0
            score = lexical_score + min(item.importance, 5) * 0.08
            scored.append((score, len(matched), item.updated_at, item))
        scored.sort(key=lambda entry: (entry[0], entry[1], entry[2]), reverse=True)
        return [entry[3] for entry in scored[:limit]]
