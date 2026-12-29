from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import PlainTextResponse
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.intelligence.router import get_router
from app.modules.email_service import EmailService
from app.modules.freelance_service import FreelanceService
from app.modules.pairing_service import PairingService
from app.modules.social_service import SocialService
from app.modules.video_service import VideoService
from app.schemas.schemas import (
    EmailDraftCreate,
    EmailDraftOut,
    EmailDraftUpdate,
    EmailGenerateRequest,
    IncomeCreate,
    IncomeOut,
    LeadCreate,
    LeadOut,
    LeadUpdate,
    PairedDeviceCreate,
    PairedDeviceCreated,
    PairedDeviceOut,
    PairingTokenVerifyOut,
    PairingTokenVerifyRequest,
    ProposalRequest,
    SocialAccountCreate,
    SocialAccountOut,
    SocialGenerateRequest,
    SocialPostCreate,
    SocialPostOut,
    SocialPostUpdate,
    VideoProjectCreate,
    VideoProjectOut,
    VideoProjectUpdate,
)
from app.security.auth import require_owner_auth

router = APIRouter()


# --- Email Assistant ---
@router.get("/email/drafts", response_model=list[EmailDraftOut])
def list_email_drafts(status: str = Query(default=""), db: Session = Depends(get_db)):
    return EmailService(db, get_router()).list_drafts(status=status)


@router.post("/email/drafts", response_model=EmailDraftOut, status_code=201)
def create_email_draft(payload: EmailDraftCreate, db: Session = Depends(get_db)):
    try:
        return EmailService(db, get_router()).create_draft(payload)
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc


@router.post("/email/generate", response_model=EmailDraftOut, status_code=201)
async def generate_email_draft(payload: EmailGenerateRequest, db: Session = Depends(get_db)):
    try:
        return await EmailService(db, get_router()).generate_draft(payload)
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc


@router.patch("/email/drafts/{draft_id}", response_model=EmailDraftOut)
def update_email_draft(draft_id: str, payload: EmailDraftUpdate, db: Session = Depends(get_db)):
    try:
        draft = EmailService(db, get_router()).update_draft(draft_id, payload)
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    if not draft:
        raise HTTPException(status_code=404, detail="Email draft not found")
    return draft


@router.post("/email/drafts/{draft_id}/approve")
def approve_email_draft(
    draft_id: str,
    attempt_smtp: bool = False,
    approval_id: str | None = None,
    db: Session = Depends(get_db),
    _actor: str = Depends(require_owner_auth),
):
    draft, note = EmailService(db, get_router()).approve_and_optionally_send(
        draft_id, attempt_smtp=attempt_smtp, approval_id=approval_id
    )
    if not draft:
        raise HTTPException(status_code=404, detail="Email draft not found")
    return {"draft": EmailDraftOut.model_validate(draft), "note": note}


@router.delete("/email/drafts/{draft_id}")
def delete_email_draft(
    draft_id: str,
    approval_id: str | None = None,
    db: Session = Depends(get_db),
    _actor: str = Depends(require_owner_auth),
):
    try:
        deleted = EmailService(db, get_router()).delete_draft(draft_id, approval_id=approval_id)
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    if not deleted:
        raise HTTPException(status_code=404, detail="Email draft not found")
    return {"deleted": True, "id": draft_id}


# --- Freelance & Income Hub ---
@router.get("/freelance/leads", response_model=list[LeadOut])
def list_leads(status: str = Query(default=""), db: Session = Depends(get_db)):
    return FreelanceService(db, get_router()).list_leads(status=status)


@router.post("/freelance/leads", response_model=LeadOut, status_code=201)
def create_lead(payload: LeadCreate, db: Session = Depends(get_db)):
    try:
        return FreelanceService(db, get_router()).create_lead(payload)
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc


@router.patch("/freelance/leads/{lead_id}", response_model=LeadOut)
def update_lead(lead_id: str, payload: LeadUpdate, db: Session = Depends(get_db)):
    try:
        lead = FreelanceService(db, get_router()).update_lead(lead_id, payload)
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    if not lead:
        raise HTTPException(status_code=404, detail="Lead not found")
    return lead


@router.delete("/freelance/leads/{lead_id}")
def delete_lead(
    lead_id: str,
    approval_id: str | None = None,
    db: Session = Depends(get_db),
    _actor: str = Depends(require_owner_auth),
):
    try:
        deleted = FreelanceService(db, get_router()).delete_lead(lead_id, approval_id=approval_id)
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    if not deleted:
        raise HTTPException(status_code=404, detail="Lead not found")
    return {"deleted": True, "id": lead_id}


@router.post("/freelance/proposal")
async def generate_proposal(payload: ProposalRequest, db: Session = Depends(get_db)):
    try:
        return await FreelanceService(db, get_router()).generate_proposal(payload)
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc


@router.get("/freelance/income", response_model=list[IncomeOut])
def list_income(db: Session = Depends(get_db)):
    return FreelanceService(db, get_router()).list_income()


@router.post("/freelance/income", response_model=IncomeOut, status_code=201)
def add_income(payload: IncomeCreate, db: Session = Depends(get_db)):
    try:
        return FreelanceService(db, get_router()).add_income(payload)
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc


@router.delete("/freelance/income/{entry_id}")
def delete_income(
    entry_id: str,
    approval_id: str | None = None,
    db: Session = Depends(get_db),
    _actor: str = Depends(require_owner_auth),
):
    try:
        deleted = FreelanceService(db, get_router()).delete_income(entry_id, approval_id=approval_id)
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    if not deleted:
        raise HTTPException(status_code=404, detail="Income entry not found")
    return {"deleted": True, "id": entry_id}


# --- Social Media Manager ---
@router.get("/social/accounts", response_model=list[SocialAccountOut])
def list_social_accounts(db: Session = Depends(get_db)):
    return SocialService(db, get_router()).list_accounts()


@router.post("/social/accounts", response_model=SocialAccountOut, status_code=201)
def add_social_account(payload: SocialAccountCreate, db: Session = Depends(get_db)):
    try:
        return SocialService(db, get_router()).add_account(payload)
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc


@router.delete("/social/accounts/{account_id}")
def delete_social_account(
    account_id: str,
    approval_id: str | None = None,
    db: Session = Depends(get_db),
    _actor: str = Depends(require_owner_auth),
):
    try:
        deleted = SocialService(db, get_router()).delete_account(account_id, approval_id=approval_id)
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    if not deleted:
        raise HTTPException(status_code=404, detail="Account not found")
    return {"deleted": True, "id": account_id}


@router.get("/social/posts", response_model=list[SocialPostOut])
def list_social_posts(platform: str = Query(default=""), db: Session = Depends(get_db)):
    return SocialService(db, get_router()).list_posts(platform=platform)


@router.post("/social/posts", response_model=SocialPostOut, status_code=201)
def create_social_post(payload: SocialPostCreate, db: Session = Depends(get_db)):
    try:
        return SocialService(db, get_router()).create_post(payload)
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc


@router.post("/social/generate", response_model=SocialPostOut, status_code=201)
async def generate_social_post(payload: SocialGenerateRequest, db: Session = Depends(get_db)):
    try:
        return await SocialService(db, get_router()).generate_post(payload)
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc


@router.patch("/social/posts/{post_id}", response_model=SocialPostOut)
def update_social_post(
    post_id: str,
    payload: SocialPostUpdate,
    approval_id: str | None = None,
    db: Session = Depends(get_db),
    _actor: str = Depends(require_owner_auth),
):
    try:
        post = SocialService(db, get_router()).update_post(post_id, payload, approval_id=approval_id)
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    if not post:
        raise HTTPException(status_code=404, detail="Social post not found")
    return post


@router.delete("/social/posts/{post_id}")
def delete_social_post(
    post_id: str,
    approval_id: str | None = None,
    db: Session = Depends(get_db),
    _actor: str = Depends(require_owner_auth),
):
    try:
        deleted = SocialService(db, get_router()).delete_post(post_id, approval_id=approval_id)
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    if not deleted:
        raise HTTPException(status_code=404, detail="Social post not found")
    return {"deleted": True, "id": post_id}


# --- Video Studio ---
@router.get("/video/projects", response_model=list[VideoProjectOut])
def list_video_projects(db: Session = Depends(get_db)):
    return VideoService(db, get_router()).list_projects()


@router.post("/video/projects", response_model=VideoProjectOut, status_code=201)
def create_video_project(payload: VideoProjectCreate, db: Session = Depends(get_db)):
    try:
        return VideoService(db, get_router()).create_project(payload)
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc


@router.patch("/video/projects/{project_id}", response_model=VideoProjectOut)
def update_video_project(project_id: str, payload: VideoProjectUpdate, db: Session = Depends(get_db)):
    try:
        project = VideoService(db, get_router()).update_project(project_id, payload)
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    if not project:
        raise HTTPException(status_code=404, detail="Video project not found")
    return project


@router.post("/video/projects/{project_id}/script", response_model=VideoProjectOut)
async def generate_video_script(project_id: str, db: Session = Depends(get_db)):
    try:
        project = await VideoService(db, get_router()).generate_script(project_id)
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    if not project:
        raise HTTPException(status_code=404, detail="Video project not found")
    return project


@router.post("/video/projects/{project_id}/render", response_model=VideoProjectOut)
def render_video_project(
    project_id: str,
    db: Session = Depends(get_db),
    _actor: str = Depends(require_owner_auth),
):
    project = VideoService(db, get_router()).render_preview_mp4(project_id)
    if not project:
        raise HTTPException(status_code=404, detail="Video project not found")
    return project


@router.get("/video/projects/{project_id}/srt", response_class=PlainTextResponse)
def download_video_srt(project_id: str, db: Session = Depends(get_db)):
    srt = VideoService(db, get_router()).get_srt(project_id)
    if srt is None:
        raise HTTPException(status_code=404, detail="Video project not found")
    return srt


@router.delete("/video/projects/{project_id}")
def delete_video_project(
    project_id: str,
    approval_id: str | None = None,
    db: Session = Depends(get_db),
    _actor: str = Depends(require_owner_auth),
):
    try:
        deleted = VideoService(db, get_router()).delete_project(project_id, approval_id=approval_id)
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    if not deleted:
        raise HTTPException(status_code=404, detail="Video project not found")
    return {"deleted": True, "id": project_id}


# --- Android Companion Pairing ---
@router.get("/pairing/devices", response_model=list[PairedDeviceOut])
def list_paired_devices(db: Session = Depends(get_db)):
    return PairingService(db).list_devices()


@router.post("/pairing/devices", response_model=PairedDeviceCreated, status_code=201)
def create_paired_device(
    payload: PairedDeviceCreate,
    db: Session = Depends(get_db),
    _actor: str = Depends(require_owner_auth),
):
    try:
        device, access_token = PairingService(db).create_device(payload)
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    device_data = PairedDeviceOut.model_validate(device).model_dump()
    return PairedDeviceCreated.model_validate({**device_data, "access_token": access_token})


@router.post("/pairing/verify", response_model=PairingTokenVerifyOut)
def verify_paired_device_token(
    payload: PairingTokenVerifyRequest,
    db: Session = Depends(get_db),
) -> PairingTokenVerifyOut:
    device = PairingService(db).verify_token(payload.access_token)
    if device is None:
        raise HTTPException(status_code=401, detail="Invalid or revoked pairing token.")
    return PairingTokenVerifyOut(
        device_id=device.id,
        device_name=device.device_name,
        permissions=device.permissions,
    )


@router.delete("/pairing/devices/{device_id}")
def revoke_paired_device(
    device_id: str,
    approval_id: str | None = None,
    db: Session = Depends(get_db),
    _actor: str = Depends(require_owner_auth),
):
    try:
        deleted = PairingService(db).revoke_device(device_id, approval_id=approval_id)
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    if not deleted:
        raise HTTPException(status_code=404, detail="Paired device not found")
    return {"deleted": True, "id": device_id}
