from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.orm import Session

from app.conversation.service import ConversationService
from app.core.database import get_db
from app.intelligence.router import get_router
from app.schemas.schemas import (
    ChatRequest,
    ChatResponse,
    ConversationDetailOut,
    ConversationOut,
    ProviderInfo,
)
from app.security.auth import require_owner_auth, stable_owner_id

router = APIRouter()


@router.post("/chat", response_model=ChatResponse)
async def chat(
    payload: ChatRequest,
    db: Session = Depends(get_db),
    actor: str = Depends(require_owner_auth),
) -> ChatResponse:
    service = ConversationService(db, get_router(), owner_id=stable_owner_id(actor))
    try:
        return await service.chat(payload)
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    except LookupError as exc:
        raise HTTPException(status_code=404, detail="Conversation not found") from exc


@router.get("/conversations", response_model=list[ConversationOut])
def list_conversations(
    db: Session = Depends(get_db),
    actor: str = Depends(require_owner_auth),
) -> list[ConversationOut]:
    service = ConversationService(db, get_router(), owner_id=stable_owner_id(actor))
    return service.list_conversations()


@router.get("/conversations/{conversation_id}", response_model=ConversationDetailOut)
def get_conversation(
    conversation_id: str,
    db: Session = Depends(get_db),
    actor: str = Depends(require_owner_auth),
) -> ConversationDetailOut:
    service = ConversationService(db, get_router(), owner_id=stable_owner_id(actor))
    conv = service.get_conversation(conversation_id)
    if not conv:
        raise HTTPException(status_code=404, detail="Conversation not found")
    return ConversationDetailOut.model_validate(conv)


@router.delete("/conversations/{conversation_id}")
def delete_conversation(
    conversation_id: str,
    approval_id: str | None = None,
    db: Session = Depends(get_db),
    _actor: str = Depends(require_owner_auth),
) -> dict:
    service = ConversationService(db, get_router(), owner_id=stable_owner_id(_actor))
    try:
        deleted = service.delete_conversation(conversation_id, approval_id=approval_id)
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    if not deleted:
        raise HTTPException(status_code=404, detail="Conversation not found")
    return {"deleted": True, "id": conversation_id}


@router.get("/providers", response_model=list[ProviderInfo])
async def list_providers(_actor: str = Depends(require_owner_auth)) -> list[ProviderInfo]:
    return await get_router().list_providers()


@router.get("/providers/health", response_model=list[ProviderInfo])
async def providers_health(_actor: str = Depends(require_owner_auth)) -> list[ProviderInfo]:
    return await get_router().list_providers()
