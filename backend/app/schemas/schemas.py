from __future__ import annotations

from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field


class ORMBase(BaseModel):
    model_config = ConfigDict(from_attributes=True)


# --- Health & System ---
class HealthResponse(BaseModel):
    status: str
    service: str
    version: str
    database: str
    ollama_available: bool
    ollama_models: list[str]
    cloud_configured: bool
    ffmpeg_available: bool


class SystemStatsResponse(BaseModel):
    os: str
    cpu_percent: float
    cpu_cores: int
    ram_total_gb: float
    ram_used_gb: float
    ram_percent: float
    disk_total_gb: float
    disk_free_gb: float
    disk_percent: float
    uptime_seconds: int


# --- Chat & Conversations ---
class ChatRequest(BaseModel):
    message: str = Field(min_length=1, max_length=16000)
    conversation_id: str | None = None
    preference: str = Field(default="auto")  # auto | local | cloud
    model: str | None = None
    language: Literal["auto", "en", "hi", "hinglish"] = Field(default="en")
    include_memory: bool = True
    is_private: bool = False


class MessageOut(ORMBase):
    id: str
    conversation_id: str
    role: str
    content: str
    provider: str
    model: str
    latency_ms: int
    created_at: datetime


class ConversationOut(ORMBase):
    id: str
    title: str
    language: str
    is_private: bool
    created_at: datetime
    updated_at: datetime
    message_count: int = 0


class ConversationDetailOut(ORMBase):
    id: str
    title: str
    language: str
    is_private: bool
    created_at: datetime
    updated_at: datetime
    messages: list[MessageOut]


class ChatResponse(BaseModel):
    conversation_id: str
    language: Literal["en", "hi", "hinglish"]
    is_private: bool
    user_message: MessageOut
    assistant_message: MessageOut
    provider_used: str
    model_used: str
    fallback_used: bool
    latency_ms: int
    memories_used: int = 0


# --- Providers ---
class ProviderInfo(BaseModel):
    name: str
    kind: str  # local | cloud
    available: bool
    models: list[str]
    default_model: str
    details: str = ""


# --- Memory ---
MemoryCategory = Literal["fact", "preference", "project", "contact", "goal", "rule", "note"]


class MemoryCreate(BaseModel):
    memory_type: MemoryCategory = "fact"
    content: str = Field(min_length=1, max_length=4000)
    tags: str = ""
    importance: int = Field(default=3, ge=1, le=5)
    is_private: bool = True


class MemoryUpdate(BaseModel):
    memory_type: MemoryCategory | None = None
    content: str | None = Field(default=None, min_length=1, max_length=4000)
    tags: str | None = None
    importance: int | None = Field(default=None, ge=1, le=5)
    is_private: bool | None = None


class MemoryOut(ORMBase):
    id: str
    memory_type: str
    content: str
    tags: str
    importance: int
    is_private: bool
    memory_key: str | None
    source_conversation_id: str | None
    source_message_id: str | None
    created_at: datetime
    updated_at: datetime
    expires_at: datetime | None


# --- Tools ---
class ToolSpec(BaseModel):
    name: str
    description: str
    category: str
    requires_approval: bool
    parameters: dict[str, str]


class ToolExecuteRequest(BaseModel):
    tool_name: str
    arguments: dict[str, Any] = Field(default_factory=dict)
    approved: bool = False  # Legacy flag: ignored for Yellow/Red Zone enforcement
    approval_id: str | None = None


class ToolExecutionOut(ORMBase):
    id: str
    tool_name: str
    input_json: str
    output_json: str
    approval_status: str
    execution_status: str
    created_at: datetime


# --- Agent ---
class AgentPlanRequest(BaseModel):
    objective: str = Field(min_length=3, max_length=2000)
    language: str = "en"


class AgentTaskOut(ORMBase):
    id: str
    objective: str
    status: str
    steps_json: str
    result_summary: str
    requires_approval: bool
    created_at: datetime
    updated_at: datetime


# --- Email ---
class EmailDraftCreate(BaseModel):
    to_address: str = ""
    subject: str = ""
    body: str = ""
    tone: str = "professional"
    category: str = "general"


class EmailDraftUpdate(BaseModel):
    to_address: str | None = None
    subject: str | None = None
    body: str | None = None
    tone: str | None = None
    category: str | None = None
    status: str | None = None


class EmailGenerateRequest(BaseModel):
    purpose: str = Field(min_length=3, max_length=2000)
    to_address: str = ""
    recipient_name: str = ""
    tone: str = "professional"
    category: str = "outreach"
    language: str = "en"
    context: str = ""


class EmailDraftOut(ORMBase):
    id: str
    to_address: str
    subject: str
    body: str
    tone: str
    category: str
    status: str
    created_at: datetime
    updated_at: datetime


# --- Freelance ---
class LeadCreate(BaseModel):
    client_name: str = Field(min_length=1, max_length=200)
    company: str = ""
    contact_email: str = ""
    source: str = "LinkedIn"
    project_title: str = ""
    budget_inr: float = 0.0
    status: str = "lead"
    score: int = Field(default=60, ge=0, le=100)
    notes: str = ""


class LeadUpdate(BaseModel):
    client_name: str | None = None
    company: str | None = None
    contact_email: str | None = None
    source: str | None = None
    project_title: str | None = None
    budget_inr: float | None = None
    status: str | None = None
    score: int | None = Field(default=None, ge=0, le=100)
    notes: str | None = None
    proposal_text: str | None = None


class LeadOut(ORMBase):
    id: str
    client_name: str
    company: str
    contact_email: str
    source: str
    project_title: str
    budget_inr: float
    status: str
    score: int
    notes: str
    proposal_text: str
    created_at: datetime
    updated_at: datetime


class ProposalRequest(BaseModel):
    lead_id: str | None = None
    client_name: str = ""
    project_title: str = Field(min_length=2, max_length=300)
    budget_inr: float = 0.0
    skills: str = "Full-stack development, AI automation, React, Python"
    notes: str = ""


class IncomeCreate(BaseModel):
    source: str = Field(min_length=1, max_length=200)
    description: str = ""
    amount_inr: float = Field(ge=0)
    status: str = "received"


class IncomeOut(ORMBase):
    id: str
    source: str
    description: str
    amount_inr: float
    status: str
    recorded_at: datetime


# --- Social ---
class SocialAccountCreate(BaseModel):
    platform: str
    handle: str
    display_name: str = ""
    notes: str = ""


class SocialAccountOut(ORMBase):
    id: str
    platform: str
    handle: str
    display_name: str
    connection_status: str
    notes: str
    created_at: datetime


class SocialPostCreate(BaseModel):
    platform: str = "linkedin"
    title: str = ""
    content: str = ""
    hashtags: str = ""
    scheduled_for: str = ""


class SocialPostUpdate(BaseModel):
    platform: str | None = None
    title: str | None = None
    content: str | None = None
    hashtags: str | None = None
    scheduled_for: str | None = None
    status: str | None = None


class SocialPostOut(ORMBase):
    id: str
    platform: str
    title: str
    content: str
    hashtags: str
    scheduled_for: str
    status: str
    created_at: datetime
    updated_at: datetime


class SocialGenerateRequest(BaseModel):
    platform: str = "linkedin"
    topic: str = Field(min_length=3, max_length=1000)
    tone: str = "insightful"
    language: str = "en"


# --- Video Studio ---
class VideoProjectCreate(BaseModel):
    title: str = Field(min_length=1, max_length=250)
    topic: str = ""
    platform: str = "youtube_shorts"
    duration_seconds: int = Field(default=30, ge=5, le=600)
    language: str = "en"


class VideoProjectUpdate(BaseModel):
    title: str | None = None
    topic: str | None = None
    platform: str | None = None
    duration_seconds: int | None = Field(default=None, ge=5, le=600)
    language: str | None = None
    script_text: str | None = None
    scenes_json: str | None = None
    status: str | None = None


class VideoProjectOut(ORMBase):
    id: str
    title: str
    topic: str
    platform: str
    duration_seconds: int
    language: str
    script_text: str
    scenes_json: str
    status: str
    output_path: str
    render_log: str
    created_at: datetime
    updated_at: datetime


# --- Android Pairing ---
class PairedDeviceCreate(BaseModel):
    device_name: str = Field(min_length=1, max_length=120)
    platform: str = "android"
    permissions: str = "chat,voice,memory_read"


class PairedDeviceOut(ORMBase):
    id: str
    device_name: str
    platform: str
    pairing_code: str
    token_preview: str
    permissions: str
    is_active: bool
    created_at: datetime
    last_seen_at: datetime | None


class PairedDeviceCreated(PairedDeviceOut):
    access_token: str


class PairingTokenVerifyRequest(BaseModel):
    access_token: str = Field(min_length=32, max_length=128)


class PairingTokenVerifyOut(BaseModel):
    authenticated: bool = True
    device_id: str
    device_name: str
    permissions: str


# --- Security Authority, Emergency Stop, Approvals & Daily Policies ---
class SecurityStatusOut(BaseModel):
    mode: str  # active | emergency_stopped
    reason: str
    triggered_by: str
    triggered_at: datetime | None
    resumed_at: datetime | None
    auth_mode: str  # local_loopback | token_required
    pending_approvals: int
    active_policies: int


class EmergencyStopRequest(BaseModel):
    reason: str = Field(default="Manual Emergency Stop triggered by owner.", max_length=500)
    triggered_by: str = Field(default="owner", max_length=120)


class EmergencyStopResult(BaseModel):
    mode: str
    reason: str
    cancelled_agent_tasks: int
    cancelled_approvals: int
    triggered_at: datetime | None
    audit_log_id: str


class ResumeOperationsRequest(BaseModel):
    confirm_resume: bool = False
    reason: str = Field(default="Owner explicitly resumed ORBIT operations.", max_length=500)


class ApprovalRequestCreate(BaseModel):
    action_type: str = Field(min_length=2, max_length=100)
    resource_summary: str = Field(default="", max_length=300)
    payload: dict[str, Any] = Field(default_factory=dict)
    requested_by: str = Field(default="user", max_length=120)
    ttl_minutes: int = Field(default=30, ge=1, le=1440)


class ApprovalDecisionRequest(BaseModel):
    decision_note: str = Field(default="", max_length=500)


class ApprovalRequestOut(ORMBase):
    id: str
    action_type: str
    zone: str
    resource_summary: str
    payload_json: str
    action_hash: str
    status: str
    requested_by: str
    decision_note: str
    created_at: datetime
    decided_at: datetime | None
    consumed_at: datetime | None
    expires_at: datetime


class DailyPolicyUpdate(BaseModel):
    max_per_day: int = Field(ge=0, le=1000)
    enabled: bool = False
    notes: str = Field(default="", max_length=500)


class DailyPolicyOut(ORMBase):
    id: str
    action_type: str
    max_per_day: int
    used_today: int
    quota_date: str
    enabled: bool
    notes: str
    updated_at: datetime
