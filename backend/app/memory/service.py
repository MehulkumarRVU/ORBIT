from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from math import log

from sqlalchemy import and_, desc, or_, select, update
from sqlalchemy.orm import Session

from app.agents.registry import AgentDefinition, AgentRegistry, definition_fingerprint, get_agent_registry
from app.core.text import normalize_unicode_text
from app.models.entities import AgentMemoryShareGrant, AgentTask, Conversation, Memory, ToolExecution
from app.schemas.schemas import AgentMemoryShareCreate, MemoryCreate, MemoryUpdate
from app.security.authority import SecurityAuthority
from app.security.zones import contains_sensitive_credential

_EXPLICIT_MEMORY = re.compile(
    r"^\s*(?:(?:actually|correction|update)[:,]?\s*)?(?:please\s+)?(?:remember(?:\s+that)?|save\s+(?:this|that)\s+to\s+memory|"
    r"save\s+to\s+memory|store\s+in\s+memory)\s*[:,\-]?\s*(?P<content>.+?)\s*[.!]?\s*$",
    re.IGNORECASE,
)
_TOKEN_RE = re.compile(r"[^\W_]+", re.UNICODE)
_MEMORY_SCOPES = frozenset({"user", "project", "task", "agent"})
_MAX_AGENT_CONTEXT_ITEMS = 5
_MAX_AGENT_CONTEXT_CHARS = 5000
_MAX_AGENT_MEMORY_PREVIEW_CHARS = 320
_MAX_AGENT_CONTEXT_ITEM_CHARS = 1600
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


@dataclass(frozen=True, slots=True)
class RetrievedMemory:
    memory: Memory
    relevance_score: float
    relevance_explanation: str
    context_text: str
    shared_from_agent_id: str | None = None
    share_grant_id: str | None = None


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


def _semantic_memory_key(value: str | None) -> str | None:
    if value is None:
        return None
    return value.rsplit(":", 1)[-1] if value.startswith("ctx:") else value


def _scoped_memory_key(value: str | None, memory_scope: str, agent_id: str | None) -> str | None:
    semantic_key = _semantic_memory_key(value)
    if semantic_key is None or memory_scope == "user":
        return semantic_key
    namespace = f"{memory_scope}:{agent_id or ''}"
    namespace_hash = hashlib.sha256(namespace.encode("utf-8")).hexdigest()[:12]
    return f"ctx:{memory_scope}:{namespace_hash}:{semantic_key}"[:120]


def _coerce_utc(value: datetime) -> datetime:
    return value.replace(tzinfo=timezone.utc) if value.tzinfo is None else value.astimezone(timezone.utc)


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


def _rank_candidates(
    query: str,
    specialization: str,
    candidates: list[Memory],
    *,
    limit: int,
    max_chars: int,
) -> list[RetrievedMemory]:
    task_terms = _tokens(query)
    if not task_terms or limit <= 0 or max_chars <= 0:
        return []
    specialization_terms = _tokens(specialization)
    document_tokens = {
        item.id: _tokens(
            f"{item.content} {item.tags} {item.memory_type} {item.memory_scope} {item.agent_id or ''}"
        )
        for item in candidates
    }
    document_frequency = {
        term: sum(term in terms for terms in document_tokens.values())
        for term in task_terms
    }
    normalized_query = _canonical_content(query)
    now = _utcnow()
    scored: list[tuple[float, int, datetime, set[str], int, Memory]] = []
    for item in candidates:
        terms = document_tokens[item.id]
        matched_task_terms = task_terms & terms
        if not matched_task_terms:
            continue
        matched_specialization_terms = specialization_terms & terms
        lexical_score = sum(
            log(1 + (len(candidates) - document_frequency[term] + 0.5) / (document_frequency[term] + 0.5))
            for term in matched_task_terms
        )
        if normalized_query and normalized_query in _canonical_content(item.content):
            lexical_score += 2.0
        try:
            age_days = max(0.0, (now - _coerce_utc(item.updated_at)).total_seconds() / 86400)
        except (AttributeError, TypeError):
            age_days = 36500.0
        recency_bonus = 0.4 / (1 + age_days / 45)
        score = (
            lexical_score
            + len(matched_specialization_terms) * 0.2
            + min(item.importance, 5) * 0.08
            + recency_bonus
        )
        scored.append((
            score,
            len(matched_task_terms),
            _coerce_utc(item.updated_at),
            matched_task_terms,
            len(matched_specialization_terms),
            item,
        ))

    scored.sort(key=lambda entry: (entry[0], entry[1], entry[2]), reverse=True)
    results: list[RetrievedMemory] = []
    remaining_chars = max_chars
    for score, _match_count, _updated_at, matched, specialization_matches, item in scored:
        if remaining_chars <= 0 or len(results) >= limit:
            break
        context_text = item.content[:min(remaining_chars, _MAX_AGENT_CONTEXT_ITEM_CHARS)]
        if not context_text:
            continue
        remaining_chars -= len(context_text)
        explanation = f"Matched {len(matched)} task terms"
        if specialization_matches:
            explanation += f" and {specialization_matches} agent-specialization terms"
        results.append(RetrievedMemory(
            memory=item,
            relevance_score=round(score, 4),
            relevance_explanation=explanation + "; ranked by relevance, importance, and recency.",
            context_text=context_text,
        ))
    return results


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
    def _assert_safe_content(content: str, tags: str = "") -> None:
        if contains_sensitive_credential({"content": content, "tags": tags}):
            raise PermissionError("Credential material cannot be stored in persistent memory.")

    def _validate_scope(
        self,
        memory_scope: str,
        agent_id: str | None,
        registry: AgentRegistry,
    ) -> None:
        if memory_scope not in _MEMORY_SCOPES:
            raise PermissionError("Memory scope is unsupported.")
        if (memory_scope == "agent") != (agent_id is not None):
            raise PermissionError("Agent-scoped memory requires exactly one registered agent ID.")
        if agent_id is not None:
            try:
                registry.resolve(agent_id)
            except (LookupError, PermissionError) as exc:
                raise PermissionError("Memory agent scope is not registered and enabled.") from exc

    @staticmethod
    def _share_agent_definition(agent_id: str, registry: AgentRegistry) -> tuple[AgentDefinition, str]:
        try:
            definition = registry.resolve(agent_id)
        except (LookupError, PermissionError) as exc:
            raise PermissionError("Memory sharing requires current, enabled agent definitions.") from exc
        if definition.memory_access != "owner_memory":
            raise PermissionError("Both agents must be authorized for owner-memory context.")
        return definition, definition_fingerprint(definition)

    def _share_grant_is_current(
        self,
        grant: AgentMemoryShareGrant,
        memory: Memory,
        *,
        recipient_agent_id: str,
        privacy_ceiling: str,
        registry: AgentRegistry,
    ) -> bool:
        now = _utcnow()
        if (
            grant.owner_id != self.owner_id
            or grant.memory_id != memory.id
            or grant.recipient_agent_id != recipient_agent_id
            or grant.source_agent_id == recipient_agent_id
            or grant.permitted_scope != "planning_context"
            or grant.revoked_at is not None
            or _coerce_utc(grant.expires_at) <= now
            or memory.owner_id != self.owner_id
            or memory.memory_scope != "agent"
            or memory.agent_id != grant.source_agent_id
            or memory.revoked_at is not None
            or (memory.expires_at is not None and _coerce_utc(memory.expires_at) <= now)
            or memory.is_private != grant.memory_is_private
            or (memory.is_private and privacy_ceiling != "local_only")
            or hashlib.sha256(memory.content.encode("utf-8")).hexdigest() != grant.memory_content_sha256
            or contains_sensitive_credential({"content": memory.content, "tags": memory.tags})
            or privacy_ceiling not in {"local_only", "cloud_allowed"}
        ):
            return False
        try:
            source_pinned = registry.resolve(grant.source_agent_id, grant.source_registry_version)
            source_current = registry.resolve(grant.source_agent_id)
            recipient_pinned = registry.resolve(grant.recipient_agent_id, grant.recipient_registry_version)
            recipient_current = registry.resolve(grant.recipient_agent_id)
        except (LookupError, PermissionError):
            return False
        return (
            source_pinned.memory_access == "owner_memory"
            and recipient_pinned.memory_access == "owner_memory"
            and source_pinned.version == source_current.version == grant.source_registry_version
            and recipient_pinned.version == recipient_current.version == grant.recipient_registry_version
            and definition_fingerprint(source_pinned) == grant.source_definition_fingerprint
            and definition_fingerprint(recipient_pinned) == grant.recipient_definition_fingerprint
        )

    def _add_share_audit(self, event: str, payload: dict[str, object]) -> None:
        safe_payload = self.security.sanitize_audit_payload({"event": event, **payload})
        self.db.add(ToolExecution(
            tool_name=f"memory_share:{event}",
            input_json=json.dumps(safe_payload, ensure_ascii=False, sort_keys=True),
            output_json=json.dumps({"event": event}, ensure_ascii=False),
            approval_status="auto",
            execution_status="success",
        ))

    def upsert_memory(
        self,
        payload: MemoryCreate,
        *,
        memory_key: str | None = None,
        source_conversation_id: str | None = None,
        source_message_id: str | None = None,
        registry: AgentRegistry | None = None,
    ) -> MemoryWriteResult:
        content = normalize_unicode_text(payload.content.strip())
        tags = normalize_unicode_text(payload.tags.strip())
        self._assert_safe_content(content, tags)
        active_registry = registry or get_agent_registry()
        self._validate_scope(payload.memory_scope, payload.agent_id, active_registry)
        if payload.source_task_id:
            source_task = self.db.scalar(select(AgentTask).where(
                AgentTask.id == payload.source_task_id,
                AgentTask.owner_id == self.owner_id,
            ))
            if source_task is None:
                raise PermissionError("Memory provenance task is not owned by this owner.")
            if source_task.privacy_ceiling == "local_only" and not payload.is_private:
                raise PermissionError("Local-only task provenance requires private memory.")
        if source_conversation_id:
            source_conversation = self.db.scalar(select(Conversation).where(
                Conversation.id == source_conversation_id,
                Conversation.owner_id == self.owner_id,
            ))
            if source_conversation is not None and source_conversation.is_private and not payload.is_private:
                raise PermissionError("Private conversation provenance requires private memory.")
        now = _utcnow()
        expires_at = payload.expires_at
        if expires_at is None and payload.memory_scope in {"task", "agent"}:
            expires_at = now + timedelta(days=90 if payload.memory_scope == "task" else 30)
        if expires_at is not None:
            expires_at = _coerce_utc(expires_at)
            if expires_at <= now:
                raise PermissionError("Memory expiration must be in the future.")
        stored_memory_key = _scoped_memory_key(memory_key, payload.memory_scope, payload.agent_id)
        decision = self.security.authorize(
            "memory_write",
            resource_summary="memory:new",
            payload={
                "memory_type": payload.memory_type,
                "memory_scope": payload.memory_scope,
                "agent_id": payload.agent_id,
                "source_task_id": payload.source_task_id,
                "content_sha256": hashlib.sha256(content.encode("utf-8")).hexdigest(),
            },
            allow_daily_policy=False,
        )
        if not decision.allowed:
            raise PermissionError(decision.reason)

        existing: Memory | None = None
        if stored_memory_key:
            existing = self.db.scalar(
                select(Memory).where(
                    Memory.owner_id == self.owner_id,
                    Memory.memory_type == payload.memory_type,
                    Memory.memory_scope == payload.memory_scope,
                    Memory.agent_id == payload.agent_id,
                    Memory.memory_key == stored_memory_key,
                    Memory.is_private.is_(payload.is_private),
                    Memory.revoked_at.is_(None),
                )
            )
        else:
            candidates = self.db.scalars(
                select(Memory).where(
                    Memory.owner_id == self.owner_id,
                    Memory.memory_type == payload.memory_type,
                    Memory.memory_scope == payload.memory_scope,
                    Memory.agent_id == payload.agent_id,
                    Memory.is_private.is_(payload.is_private),
                    Memory.memory_key.is_(None),
                    Memory.revoked_at.is_(None),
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
            existing.memory_key = stored_memory_key or existing.memory_key
            existing.memory_scope = payload.memory_scope
            existing.agent_id = payload.agent_id
            existing.source_task_id = payload.source_task_id or existing.source_task_id
            existing.expires_at = expires_at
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
            memory_scope=payload.memory_scope,
            agent_id=payload.agent_id,
            memory_key=stored_memory_key,
            source_conversation_id=source_conversation_id,
            source_message_id=source_message_id,
            source_task_id=payload.source_task_id,
            expires_at=expires_at,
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
        payload = MemoryCreate(
            memory_type=memory_type,
            memory_scope="project" if memory_type == "project" else "user",
            content=content,
            importance=4,
            is_private=True,
        )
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
        if item.revoked_at is not None:
            raise PermissionError("Revoked memories cannot be edited.")
        updates = payload.model_dump(exclude_unset=True)
        if any(
            field in updates and updates[field] is None
            for field in ("memory_type", "memory_scope", "content", "tags", "importance", "is_private")
        ):
            raise PermissionError("Memory updates cannot clear required fields.")
        for field in ("content", "tags"):
            if isinstance(updates.get(field), str):
                updates[field] = normalize_unicode_text(updates[field].strip())
        content = updates.get("content", item.content)
        tags = updates.get("tags", item.tags)
        self._assert_safe_content(content, tags)

        memory_scope = updates.get("memory_scope", item.memory_scope)
        agent_id = updates.get("agent_id", item.agent_id)
        self._validate_scope(memory_scope, agent_id, get_agent_registry())
        source_task_id = updates.get("source_task_id", item.source_task_id)
        if memory_scope == "task" and source_task_id is None:
            raise PermissionError("Task-history memories require their source task ID.")
        is_private = updates.get("is_private", item.is_private)
        for provenance_task_id in {item.source_task_id, source_task_id} - {None}:
            source_task = self.db.scalar(select(AgentTask).where(
                AgentTask.id == provenance_task_id,
                AgentTask.owner_id == self.owner_id,
            ))
            if source_task is None:
                raise PermissionError("Memory provenance task is not owned by this owner.")
            if source_task.privacy_ceiling == "local_only" and not is_private:
                raise PermissionError("Local-only task provenance requires private memory.")
        if item.source_conversation_id:
            source_conversation = self.db.scalar(select(Conversation).where(
                Conversation.id == item.source_conversation_id,
                Conversation.owner_id == self.owner_id,
            ))
            if source_conversation is not None and source_conversation.is_private and not is_private:
                raise PermissionError("Private conversation provenance requires private memory.")
        expiration_supplied = "expires_at" in updates
        expires_at = updates.get("expires_at", item.expires_at)
        if memory_scope == "user" and memory_scope != item.memory_scope and not expiration_supplied:
            expires_at = None
        if memory_scope in {"task", "agent"} and expires_at is None and (
            expiration_supplied or memory_scope != item.memory_scope
        ):
            expires_at = _utcnow() + timedelta(days=90 if memory_scope == "task" else 30)
        if expires_at is not None:
            expires_at = _coerce_utc(expires_at)
            if expires_at <= _utcnow():
                raise PermissionError("Memory expiration must be in the future.")

        semantic_key = _semantic_memory_key(item.memory_key)
        stored_memory_key = _scoped_memory_key(semantic_key, memory_scope, agent_id)
        target_type = updates.get("memory_type", item.memory_type)
        if stored_memory_key is not None:
            conflict = self.db.scalar(select(Memory.id).where(
                Memory.owner_id == self.owner_id,
                Memory.memory_type == target_type,
                Memory.memory_key == stored_memory_key,
                Memory.is_private.is_(updates.get("is_private", item.is_private)),
                Memory.id != item.id,
            ))
            if conflict is not None:
                raise PermissionError("A memory with this correction key already exists in the same scope.")
        audit_payload: dict[str, object] = {
            "updated_fields": sorted(updates),
            "memory_type": target_type,
            "memory_scope": memory_scope,
            "agent_id": agent_id,
            "source_task_id": source_task_id,
            "content_sha256": hashlib.sha256(content.encode("utf-8")).hexdigest(),
            "tags_sha256": hashlib.sha256(tags.encode("utf-8")).hexdigest(),
        }
        decision = self.security.authorize(
            "memory_write",
            resource_summary=f"memory:{memory_id}",
            payload=audit_payload,
            allow_daily_policy=False,
        )
        if not decision.allowed:
            raise PermissionError(decision.reason)
        for field, value in updates.items():
            if field in {"content", "tags", "memory_type", "memory_scope", "agent_id", "source_task_id", "expires_at"}:
                continue
            setattr(item, field, value)
        item.content = content
        item.tags = tags
        item.memory_scope = memory_scope
        item.agent_id = agent_id
        item.source_task_id = source_task_id
        item.memory_key = stored_memory_key
        item.expires_at = expires_at
        if "memory_type" in updates:
            item.memory_type = updates["memory_type"]
        item.updated_at = _utcnow()
        self.db.commit()
        self.db.refresh(item)
        return item

    def revoke_memory(self, memory_id: str) -> Memory | None:
        item = self.get_memory(memory_id)
        if item is None:
            return None
        if item.revoked_at is not None:
            return item
        decision = self.security.authorize(
            "memory_write",
            resource_summary=f"memory_revoke:{memory_id}",
            payload={"memory_id": memory_id, "memory_scope": item.memory_scope},
            allow_daily_policy=False,
        )
        if not decision.allowed:
            raise PermissionError(decision.reason)
        item.revoked_at = _utcnow()
        item.memory_key = None
        item.updated_at = item.revoked_at
        revoked_grants = self.db.execute(
            update(AgentMemoryShareGrant)
            .where(
                AgentMemoryShareGrant.owner_id == self.owner_id,
                AgentMemoryShareGrant.memory_id == item.id,
                AgentMemoryShareGrant.revoked_at.is_(None),
            )
            .values(revoked_at=item.revoked_at)
        ).rowcount
        if revoked_grants:
            self._add_share_audit(
                "memory_revoked",
                {"memory_id": item.id, "revoked_grant_count": revoked_grants},
            )
        self.db.commit()
        self.db.refresh(item)
        return item

    def create_agent_share_grant(
        self,
        payload: AgentMemoryShareCreate,
        *,
        registry: AgentRegistry | None = None,
    ) -> AgentMemoryShareGrant:
        memory = self.get_memory(payload.memory_id)
        if memory is None:
            raise LookupError("Memory not found.")
        if memory.memory_scope != "agent" or not memory.agent_id:
            raise PermissionError("Only agent-specific memories can be shared across agents.")
        if memory.revoked_at is not None or (
            memory.expires_at is not None and _coerce_utc(memory.expires_at) <= _utcnow()
        ):
            raise PermissionError("Expired or revoked memories cannot be shared.")
        self._assert_safe_content(memory.content, memory.tags)
        active_registry = registry or get_agent_registry()
        source, source_fingerprint = self._share_agent_definition(memory.agent_id, active_registry)
        recipient, recipient_fingerprint = self._share_agent_definition(payload.recipient_agent_id, active_registry)
        if source.agent_id == recipient.agent_id:
            raise PermissionError("An agent cannot create a cross-agent grant to itself.")
        if payload.permitted_scope != "planning_context":
            raise PermissionError("Only planning-context sharing is supported.")
        now = _utcnow()
        expires_at = _coerce_utc(payload.expires_at)
        if expires_at <= now or expires_at > now + timedelta(days=365):
            raise PermissionError("Share-grant expiration must be within the next 365 days.")
        memory_content_sha256 = hashlib.sha256(memory.content.encode("utf-8")).hexdigest()
        audit_payload: dict[str, object] = {
            "operation": "agent_memory_share_granted",
            "owner_id": self.owner_id,
            "memory_id": memory.id,
            "memory_is_private": memory.is_private,
            "source_agent_id": source.agent_id,
            "recipient_agent_id": recipient.agent_id,
            "permitted_scope": payload.permitted_scope,
            "source_registry_version": source.version,
            "recipient_registry_version": recipient.version,
            "expires_at": expires_at.isoformat(),
        }
        decision = self.security.authorize(
            "memory_write",
            resource_summary=f"agent_memory_share:{memory.id}:{recipient.agent_id}",
            payload=audit_payload,
            allow_daily_policy=False,
        )
        if not decision.allowed:
            raise PermissionError(decision.reason)

        existing = self.db.scalar(select(AgentMemoryShareGrant).where(
            AgentMemoryShareGrant.owner_id == self.owner_id,
            AgentMemoryShareGrant.memory_id == memory.id,
            AgentMemoryShareGrant.recipient_agent_id == recipient.agent_id,
            AgentMemoryShareGrant.permitted_scope == payload.permitted_scope,
            AgentMemoryShareGrant.source_registry_version == source.version,
            AgentMemoryShareGrant.source_definition_fingerprint == source_fingerprint,
            AgentMemoryShareGrant.recipient_registry_version == recipient.version,
            AgentMemoryShareGrant.recipient_definition_fingerprint == recipient_fingerprint,
            AgentMemoryShareGrant.memory_content_sha256 == memory_content_sha256,
            AgentMemoryShareGrant.memory_is_private.is_(memory.is_private),
            AgentMemoryShareGrant.revoked_at.is_(None),
            AgentMemoryShareGrant.expires_at > now,
        ))
        if existing is not None:
            return existing

        grant = AgentMemoryShareGrant(
            owner_id=self.owner_id,
            source_agent_id=source.agent_id,
            recipient_agent_id=recipient.agent_id,
            memory_id=memory.id,
            memory_content_sha256=memory_content_sha256,
            memory_is_private=memory.is_private,
            permitted_scope=payload.permitted_scope,
            source_registry_version=source.version,
            source_definition_fingerprint=source_fingerprint,
            recipient_registry_version=recipient.version,
            recipient_definition_fingerprint=recipient_fingerprint,
            expires_at=expires_at,
        )
        self.db.add(grant)
        self.db.flush()
        self._add_share_audit("granted", {**audit_payload, "grant_id": grant.id})
        self.db.commit()
        self.db.refresh(grant)
        return grant

    def list_agent_share_grants(
        self,
        *,
        registry: AgentRegistry | None = None,
    ) -> list[dict[str, object]]:
        active_registry = registry or get_agent_registry()
        now = _utcnow()
        grants = self.db.scalars(
            select(AgentMemoryShareGrant)
            .where(AgentMemoryShareGrant.owner_id == self.owner_id)
            .order_by(desc(AgentMemoryShareGrant.created_at), desc(AgentMemoryShareGrant.id))
        ).all()
        results: list[dict[str, object]] = []
        for grant in grants:
            memory = self.get_memory(grant.memory_id)
            if grant.revoked_at is not None:
                status = "revoked"
            elif _coerce_utc(grant.expires_at) <= now:
                status = "expired"
            elif (
                memory is None
                or memory.revoked_at is not None
                or (memory.expires_at is not None and _coerce_utc(memory.expires_at) <= now)
            ):
                status = "unavailable"
            elif not self._share_grant_is_current(
                grant,
                memory,
                recipient_agent_id=grant.recipient_agent_id,
                privacy_ceiling="local_only",
                registry=active_registry,
            ):
                status = "stale"
            else:
                status = "active"
            results.append({
                "id": grant.id,
                "memory_id": grant.memory_id,
                "source_agent_id": grant.source_agent_id,
                "recipient_agent_id": grant.recipient_agent_id,
                "permitted_scope": grant.permitted_scope,
                "source_registry_version": grant.source_registry_version,
                "recipient_registry_version": grant.recipient_registry_version,
                "created_at": grant.created_at,
                "expires_at": grant.expires_at,
                "revoked_at": grant.revoked_at,
                "status": status,
            })
        return results

    def revoke_agent_share_grant(self, grant_id: str) -> AgentMemoryShareGrant | None:
        grant = self.db.scalar(select(AgentMemoryShareGrant).where(
            AgentMemoryShareGrant.id == grant_id,
            AgentMemoryShareGrant.owner_id == self.owner_id,
        ))
        if grant is None:
            return None
        if grant.revoked_at is not None:
            return grant
        now = _utcnow()
        payload: dict[str, object] = {
            "operation": "agent_memory_share_revoked",
            "owner_id": self.owner_id,
            "grant_id": grant.id,
            "memory_id": grant.memory_id,
            "source_agent_id": grant.source_agent_id,
            "recipient_agent_id": grant.recipient_agent_id,
            "permitted_scope": grant.permitted_scope,
        }
        decision = self.security.authorize(
            "memory_write",
            resource_summary=f"agent_memory_share_revoke:{grant.id}",
            payload=payload,
            allow_daily_policy=False,
        )
        if not decision.allowed:
            raise PermissionError(decision.reason)
        grant.revoked_at = now
        self._add_share_audit("revoked", payload)
        self.db.commit()
        self.db.refresh(grant)
        return grant

    def delete_memory(self, memory_id: str, approval_id: str | None = None) -> bool:
        item = self.get_memory(memory_id)
        if not item:
            return False
        decision = self.security.authorize_delete("memory", memory_id, approval_id)
        if not decision.allowed:
            raise PermissionError(decision.reason)
        revoked_grants = self.db.execute(
            update(AgentMemoryShareGrant)
            .where(
                AgentMemoryShareGrant.owner_id == self.owner_id,
                AgentMemoryShareGrant.memory_id == item.id,
                AgentMemoryShareGrant.revoked_at.is_(None),
            )
            .values(revoked_at=_utcnow())
        ).rowcount
        if revoked_grants:
            self._add_share_audit(
                "memory_deleted",
                {"memory_id": item.id, "revoked_grant_count": revoked_grants},
            )
        self.db.delete(item)
        self.db.commit()
        return True

    def retrieve_relevant(
        self,
        text: str,
        limit: int = 5,
        include_private: bool = False,
    ) -> list[Memory]:
        if not _tokens(text) or limit <= 0:
            return []
        now = _utcnow()
        stmt = select(Memory).where(
            Memory.owner_id == self.owner_id,
            Memory.memory_scope.in_(("user", "project", "task")),
            Memory.revoked_at.is_(None),
            or_(Memory.expires_at.is_(None), Memory.expires_at > now),
        )
        if not include_private:
            stmt = stmt.where(Memory.is_private.is_(False))
        candidates = [
            item for item in self.db.scalars(stmt).all()
            if not contains_sensitive_credential({"content": item.content, "tags": item.tags})
        ]
        return [
            item.memory
            for item in _rank_candidates(
                text, "", candidates, limit=limit, max_chars=max(limit, 0) * 4000,
            )
        ]

    def retrieve_agent_context(
        self,
        text: str,
        *,
        agent_id: str,
        specialization: str,
        privacy_ceiling: str,
        memory_access: str,
        limit: int = _MAX_AGENT_CONTEXT_ITEMS,
        registry: AgentRegistry | None = None,
    ) -> list[RetrievedMemory]:
        if memory_access != "owner_memory":
            return []
        if privacy_ceiling not in {"local_only", "cloud_allowed"}:
            raise PermissionError("Agent memory retrieval requires a valid privacy ceiling.")
        if not agent_id or not _tokens(text):
            return []
        active_registry = registry or get_agent_registry()
        try:
            recipient_definition = active_registry.resolve(agent_id)
        except (LookupError, PermissionError) as exc:
            raise PermissionError("Agent memory retrieval requires a current, enabled recipient definition.") from exc
        if recipient_definition.memory_access != "owner_memory":
            return []
        now = _utcnow()
        stmt = select(Memory).where(
            Memory.owner_id == self.owner_id,
            Memory.memory_scope.in_(("user", "project", "task", "agent")),
            Memory.revoked_at.is_(None),
            or_(Memory.expires_at.is_(None), Memory.expires_at > now),
            or_(
                and_(Memory.memory_scope == "agent", Memory.agent_id == agent_id),
                and_(Memory.memory_scope != "agent", Memory.agent_id.is_(None)),
            ),
        )
        if privacy_ceiling != "local_only":
            stmt = stmt.where(Memory.is_private.is_(False))
        candidates = [
            item for item in self.db.scalars(stmt).all()
            if not contains_sensitive_credential({"content": item.content, "tags": item.tags})
        ]
        candidate_ids = {item.id for item in candidates}
        shared_sources: dict[str, tuple[str, str]] = {}
        grants = self.db.scalars(select(AgentMemoryShareGrant).where(
            AgentMemoryShareGrant.owner_id == self.owner_id,
            AgentMemoryShareGrant.recipient_agent_id == agent_id,
            AgentMemoryShareGrant.permitted_scope == "planning_context",
            AgentMemoryShareGrant.revoked_at.is_(None),
            AgentMemoryShareGrant.expires_at > now,
        ).order_by(desc(AgentMemoryShareGrant.created_at))).all()
        for grant in grants:
            memory = self.get_memory(grant.memory_id)
            if (
                memory is None
                or memory.id in candidate_ids
                or not self._share_grant_is_current(
                    grant,
                    memory,
                    recipient_agent_id=agent_id,
                    privacy_ceiling=privacy_ceiling,
                    registry=active_registry,
                )
            ):
                continue
            candidates.append(memory)
            candidate_ids.add(memory.id)
            shared_sources[memory.id] = (grant.source_agent_id, grant.id)

        ranked = _rank_candidates(
            text,
            specialization,
            candidates,
            limit=min(max(limit, 0), _MAX_AGENT_CONTEXT_ITEMS),
            max_chars=_MAX_AGENT_CONTEXT_CHARS,
        )
        results = [
            RetrievedMemory(
                memory=item.memory,
                relevance_score=item.relevance_score,
                relevance_explanation=item.relevance_explanation,
                context_text=item.context_text,
                shared_from_agent_id=shared_sources[item.memory.id][0],
                share_grant_id=shared_sources[item.memory.id][1],
            )
            if item.memory.id in shared_sources
            else item
            for item in ranked
        ]
        shared = [item for item in results if item.share_grant_id is not None]
        if shared:
            decision = self.security.authorize(
                "memory_read",
                resource_summary="agent_shared_memory_retrieval",
                payload={
                    "owner_id": self.owner_id,
                    "recipient_agent_id": agent_id,
                    "memory_ids": [item.memory.id for item in shared],
                    "source_agent_ids": [item.shared_from_agent_id for item in shared],
                    "grant_ids": [item.share_grant_id for item in shared],
                },
                allow_daily_policy=False,
                audit_on_allow=True,
            )
            if not decision.allowed:
                raise PermissionError(decision.reason)
        return results

    @staticmethod
    def context_manifest(memories: list[RetrievedMemory]) -> str:
        manifest = [
            {
                "memory_id": item.memory.id,
                "memory_type": item.memory.memory_type,
                "memory_scope": item.memory.memory_scope,
                "agent_id": item.memory.agent_id,
                "shared_from_agent_id": item.shared_from_agent_id,
                "share_grant_id": item.share_grant_id,
                "source_task_id": item.memory.source_task_id,
                "source_conversation_id": item.memory.source_conversation_id,
                "source_message_id": item.memory.source_message_id,
                "is_private": item.memory.is_private,
                "updated_at": _coerce_utc(item.memory.updated_at).isoformat(),
                "content_sha256": hashlib.sha256(item.memory.content.encode("utf-8")).hexdigest(),
                "relevance_score": item.relevance_score,
                "relevance_explanation": item.relevance_explanation,
                "used": True,
            }
            for item in memories
        ]
        return json.dumps(manifest, ensure_ascii=False, sort_keys=True, separators=(",", ":"))

    @staticmethod
    def _parse_context_manifest(context_json: str) -> list[dict[str, object]]:
        if len(context_json) > 16000:
            raise PermissionError("Persisted agent memory context exceeds its size limit.")
        try:
            parsed = json.loads(context_json or "[]")
        except (TypeError, ValueError) as exc:
            raise PermissionError("Persisted agent memory context is malformed.") from exc
        if not isinstance(parsed, list) or len(parsed) > _MAX_AGENT_CONTEXT_ITEMS:
            raise PermissionError("Persisted agent memory context has an invalid shape.")
        if any(not isinstance(item, dict) for item in parsed):
            raise PermissionError("Persisted agent memory context contains an invalid entry.")
        return parsed

    def assert_context_current(
        self,
        context_json: str,
        *,
        agent_id: str,
        privacy_ceiling: str,
        memory_access: str,
        registry: AgentRegistry | None = None,
        provider_dispatch: bool = False,
    ) -> None:
        manifest = self._parse_context_manifest(context_json)
        if manifest and (
            memory_access != "owner_memory"
            or privacy_ceiling not in {"local_only", "cloud_allowed"}
        ):
            raise PermissionError("Agent memory authorization or privacy ceiling changed.")
        active_registry = registry or get_agent_registry()
        now = _utcnow()
        shared_entries: list[dict[str, object]] = []
        for entry in manifest:
            memory_id = entry.get("memory_id")
            if not isinstance(memory_id, str):
                raise PermissionError("Persisted agent memory identity is malformed.")
            memory = self.db.scalar(select(Memory).where(
                Memory.id == memory_id,
                Memory.owner_id == self.owner_id,
                Memory.revoked_at.is_(None),
                or_(Memory.expires_at.is_(None), Memory.expires_at > now),
            ))
            if (
                memory is None
                or memory.memory_scope != entry.get("memory_scope")
                or memory.memory_scope not in _MEMORY_SCOPES
                or memory.memory_type != entry.get("memory_type")
                or memory.agent_id != entry.get("agent_id")
                or memory.source_task_id != entry.get("source_task_id")
                or memory.source_conversation_id != entry.get("source_conversation_id")
                or memory.source_message_id != entry.get("source_message_id")
                or _coerce_utc(memory.updated_at).isoformat() != entry.get("updated_at")
                or (memory.memory_scope == "agent" and memory.agent_id is None)
                or (memory.memory_scope != "agent" and memory.agent_id is not None)
                or (memory.is_private and privacy_ceiling != "local_only")
                or memory.is_private != entry.get("is_private")
                or hashlib.sha256(memory.content.encode("utf-8")).hexdigest() != entry.get("content_sha256")
                or contains_sensitive_credential({"content": memory.content, "tags": memory.tags})
            ):
                raise PermissionError("Retrieved memory changed or is no longer authorized; re-plan the task.")
            grant_id = entry.get("share_grant_id")
            shared_from_agent_id = entry.get("shared_from_agent_id")
            if memory.memory_scope == "agent" and memory.agent_id != agent_id:
                if (
                    not isinstance(grant_id, str)
                    or shared_from_agent_id != memory.agent_id
                ):
                    raise PermissionError("Cross-agent memory context has no valid sharing grant.")
                grant = self.db.scalar(
                    select(AgentMemoryShareGrant)
                    .where(
                        AgentMemoryShareGrant.id == grant_id,
                        AgentMemoryShareGrant.owner_id == self.owner_id,
                        AgentMemoryShareGrant.memory_id == memory.id,
                    )
                    .execution_options(populate_existing=True)
                )
                if (
                    grant is None
                    or not self._share_grant_is_current(
                        grant,
                        memory,
                        recipient_agent_id=agent_id,
                        privacy_ceiling=privacy_ceiling,
                        registry=active_registry,
                    )
                ):
                    raise PermissionError("Shared memory grant expired, changed, or was revoked; re-plan the task.")
                shared_entries.append(entry)
            elif grant_id is not None or shared_from_agent_id is not None:
                raise PermissionError("Persisted memory sharing provenance is inconsistent.")

        if provider_dispatch:
            dispatch_payload = {
                "owner_id": self.owner_id,
                "agent_id": agent_id,
                "memory_ids": [entry.get("memory_id") for entry in shared_entries],
                "grant_ids": [entry.get("share_grant_id") for entry in shared_entries],
                "source_agent_ids": [entry.get("shared_from_agent_id") for entry in shared_entries],
            }
            decision = self.security.authorize(
                "agent_runtime",
                resource_summary="agent_memory_provider_dispatch",
                payload=dispatch_payload,
                allow_daily_policy=False,
            )
            if not decision.allowed:
                raise PermissionError(decision.reason)
            if shared_entries:
                decision = self.security.authorize(
                    "memory_read",
                    resource_summary="agent_shared_memory_provider_dispatch",
                    payload=dispatch_payload,
                    allow_daily_policy=False,
                    audit_on_allow=True,
                )
                if not decision.allowed:
                    raise PermissionError(decision.reason)

    def context_for_display(
        self,
        context_json: str,
        *,
        agent_id: str,
        privacy_ceiling: str,
        memory_access: str,
        registry: AgentRegistry | None = None,
    ) -> list[dict[str, object]]:
        manifest = self._parse_context_manifest(context_json)
        active_registry = registry or get_agent_registry()
        results: list[dict[str, object]] = []
        for entry in manifest:
            memory_id = entry.get("memory_id")
            if not isinstance(memory_id, str):
                raise PermissionError("Persisted agent memory identity is malformed.")
            memory = self.db.scalar(select(Memory).where(
                Memory.id == memory_id,
                Memory.owner_id == self.owner_id,
            ))
            available = (
                memory_access == "owner_memory"
                and privacy_ceiling in {"local_only", "cloud_allowed"}
                and memory is not None
                and memory.revoked_at is None
                and (memory.expires_at is None or _coerce_utc(memory.expires_at) > _utcnow())
                and memory.memory_scope == entry.get("memory_scope")
                and memory.memory_scope in _MEMORY_SCOPES
                and memory.memory_type == entry.get("memory_type")
                and memory.agent_id == entry.get("agent_id")
                and memory.source_task_id == entry.get("source_task_id")
                and memory.source_conversation_id == entry.get("source_conversation_id")
                and memory.source_message_id == entry.get("source_message_id")
                and _coerce_utc(memory.updated_at).isoformat() == entry.get("updated_at")
                and (memory.memory_scope != "agent" or memory.agent_id is not None)
                and (memory.memory_scope == "agent" or memory.agent_id is None)
                and (not memory.is_private or privacy_ceiling == "local_only")
                and memory.is_private == entry.get("is_private")
                and hashlib.sha256(memory.content.encode("utf-8")).hexdigest() == entry.get("content_sha256")
                and not contains_sensitive_credential({"content": memory.content, "tags": memory.tags})
            )
            grant_id = entry.get("share_grant_id")
            shared_from_agent_id = entry.get("shared_from_agent_id")
            safe_grant_id = grant_id if isinstance(grant_id, str) else None
            safe_shared_from_agent_id = (
                shared_from_agent_id if isinstance(shared_from_agent_id, str) else None
            )
            if (grant_id is not None and safe_grant_id is None) or (
                shared_from_agent_id is not None and safe_shared_from_agent_id is None
            ):
                available = False
            if available and memory is not None and memory.memory_scope == "agent" and memory.agent_id != agent_id:
                grant = self.db.scalar(select(AgentMemoryShareGrant).where(
                    AgentMemoryShareGrant.id == safe_grant_id,
                    AgentMemoryShareGrant.owner_id == self.owner_id,
                    AgentMemoryShareGrant.memory_id == memory.id,
                )) if safe_grant_id is not None else None
                available = (
                    grant is not None
                    and safe_shared_from_agent_id == memory.agent_id
                    and self._share_grant_is_current(
                        grant,
                        memory,
                        recipient_agent_id=agent_id,
                        privacy_ceiling=privacy_ceiling,
                        registry=active_registry,
                    )
                )
            elif grant_id is not None or shared_from_agent_id is not None:
                available = False
            elif available and memory is not None and memory.memory_scope == "agent":
                available = memory.agent_id == agent_id
            results.append({
                "memory_id": memory_id,
                "memory_type": entry.get("memory_type", "fact"),
                "memory_scope": entry.get("memory_scope", "user"),
                "agent_id": entry.get("agent_id"),
                "shared_from_agent_id": safe_shared_from_agent_id,
                "share_grant_id": safe_grant_id,
                "source_task_id": entry.get("source_task_id"),
                "source_conversation_id": entry.get("source_conversation_id"),
                "source_message_id": entry.get("source_message_id"),
                "relevance_score": entry.get("relevance_score", 0.0),
                "relevance_explanation": entry.get("relevance_explanation", ""),
                "used": entry.get("used") is True,
                "available": available,
                "content_preview": (
                    memory.content[:_MAX_AGENT_MEMORY_PREVIEW_CHARS] if available and memory is not None else None
                ),
            })
        return results
