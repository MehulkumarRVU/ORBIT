from __future__ import annotations

from sqlalchemy import desc, or_, select
from sqlalchemy.orm import Session

from app.models.entities import Memory
from app.schemas.schemas import MemoryCreate, MemoryUpdate
from app.security.authority import SecurityAuthority


class MemoryService:
    def __init__(self, db: Session) -> None:
        self.db = db
        self.security = SecurityAuthority(db)

    def list_memories(self, query: str = "", memory_type: str = "", limit: int = 100) -> list[Memory]:
        stmt = select(Memory)
        if memory_type:
            stmt = stmt.where(Memory.memory_type == memory_type)
        if query.strip():
            like = f"%{query.strip()}%"
            stmt = stmt.where(or_(Memory.content.ilike(like), Memory.tags.ilike(like)))
        stmt = stmt.order_by(desc(Memory.importance), desc(Memory.created_at)).limit(limit)
        return list(self.db.scalars(stmt).all())

    def get_memory(self, memory_id: str) -> Memory | None:
        return self.db.get(Memory, memory_id)

    def create_memory(self, payload: MemoryCreate) -> Memory:
        decision = self.security.authorize(
            "memory_write",
            resource_summary="memory:new",
            payload={"content": payload.content},
            allow_daily_policy=False,
        )
        if not decision.allowed:
            raise PermissionError(decision.reason)
        item = Memory(
            memory_type=payload.memory_type,
            content=payload.content.strip(),
            tags=payload.tags.strip(),
            importance=payload.importance,
            is_private=payload.is_private,
        )
        self.db.add(item)
        self.db.commit()
        self.db.refresh(item)
        return item

    def update_memory(self, memory_id: str, payload: MemoryUpdate) -> Memory | None:
        item = self.get_memory(memory_id)
        if not item:
            return None
        updates = payload.model_dump(exclude_unset=True)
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

    def retrieve_relevant(self, text: str, limit: int = 5) -> list[Memory]:
        words = [w.lower() for w in text.split() if len(w) > 3]
        all_items = self.list_memories(limit=50)
        if not words:
            return all_items[:limit]

        scored: list[tuple[int, Memory]] = []
        for item in all_items:
            hay = f"{item.content} {item.tags} {item.memory_type}".lower()
            overlap = sum(1 for w in words if w in hay)
            score = overlap * 3 + item.importance
            if overlap > 0 or item.importance >= 4:
                scored.append((score, item))

        scored.sort(key=lambda pair: pair[0], reverse=True)
        return [pair[1] for pair in scored[:limit]]
