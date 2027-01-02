from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Query, Response
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.memory.service import MemoryService
from app.schemas.schemas import MemoryCreate, MemoryOut, MemoryUpdate
from app.security.auth import require_owner_auth, stable_owner_id

router = APIRouter(prefix="/memory")


@router.get("", response_model=list[MemoryOut])
def list_memories(
    q: str = Query(default=""),
    memory_type: str = Query(default=""),
    db: Session = Depends(get_db),
    actor: str = Depends(require_owner_auth),
) -> list[MemoryOut]:
    return [MemoryOut.model_validate(m) for m in MemoryService(db, owner_id=stable_owner_id(actor)).list_memories(query=q, memory_type=memory_type)]


@router.post("", response_model=MemoryOut, status_code=201)
def create_memory(
    payload: MemoryCreate,
    response: Response,
    db: Session = Depends(get_db),
    actor: str = Depends(require_owner_auth),
) -> MemoryOut:
    try:
        result = MemoryService(db, owner_id=stable_owner_id(actor)).upsert_memory(payload)
        response.status_code = 201 if result.created else 200
        return MemoryOut.model_validate(result.memory)
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc


@router.patch("/{memory_id}", response_model=MemoryOut)
def update_memory(
    memory_id: str,
    payload: MemoryUpdate,
    db: Session = Depends(get_db),
    actor: str = Depends(require_owner_auth),
) -> MemoryOut:
    try:
        updated = MemoryService(db, owner_id=stable_owner_id(actor)).update_memory(memory_id, payload)
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    if not updated:
        raise HTTPException(status_code=404, detail="Memory not found")
    return MemoryOut.model_validate(updated)


@router.post("/{memory_id}/revoke", response_model=MemoryOut)
def revoke_memory(
    memory_id: str,
    db: Session = Depends(get_db),
    actor: str = Depends(require_owner_auth),
) -> MemoryOut:
    try:
        revoked = MemoryService(db, owner_id=stable_owner_id(actor)).revoke_memory(memory_id)
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    if revoked is None:
        raise HTTPException(status_code=404, detail="Memory not found")
    return MemoryOut.model_validate(revoked)


@router.delete("/{memory_id}")
def delete_memory(
    memory_id: str,
    approval_id: str | None = None,
    db: Session = Depends(get_db),
    _actor: str = Depends(require_owner_auth),
) -> dict:
    try:
        deleted = MemoryService(db, owner_id=stable_owner_id(_actor)).delete_memory(memory_id, approval_id=approval_id)
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    if not deleted:
        raise HTTPException(status_code=404, detail="Memory not found")
    return {"deleted": True, "id": memory_id}
