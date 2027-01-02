from __future__ import annotations

from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator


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
MemoryScope = Literal["user", "project", "task", "agent"]


class MemoryCreate(BaseModel):
    memory_type: MemoryCategory = "fact"
    memory_scope: MemoryScope = "user"
    agent_id: str | None = Field(default=None, min_length=3, max_length=100)
    content: str = Field(min_length=1, max_length=4000)
    tags: str = ""
    importance: int = Field(default=3, ge=1, le=5)
    is_private: bool = True
    source_task_id: str | None = Field(default=None, min_length=1, max_length=36)
    expires_at: datetime | None = None

    @model_validator(mode="after")
    def validate_memory_scope(self) -> MemoryCreate:
        if (self.memory_scope == "agent") != (self.agent_id is not None):
            raise ValueError("Agent-scoped memories require an agent ID and other scopes forbid one.")
        if self.memory_scope == "task" and self.source_task_id is None:
            raise ValueError("Task-history memories require their source task ID.")
        return self


class MemoryUpdate(BaseModel):
    memory_type: MemoryCategory | None = None
    memory_scope: MemoryScope | None = None
    agent_id: str | None = Field(default=None, min_length=3, max_length=100)
    content: str | None = Field(default=None, min_length=1, max_length=4000)
    tags: str | None = None
    importance: int | None = Field(default=None, ge=1, le=5)
    is_private: bool | None = None
    source_task_id: str | None = Field(default=None, min_length=1, max_length=36)
    expires_at: datetime | None = None


class MemoryOut(ORMBase):
    id: str
    memory_type: str
    memory_scope: str = "user"
    agent_id: str | None = None
    content: str
    tags: str
    importance: int
    is_private: bool
    memory_key: str | None
    source_conversation_id: str | None
    source_message_id: str | None
    source_task_id: str | None = None
    created_at: datetime
    updated_at: datetime
    expires_at: datetime | None
    revoked_at: datetime | None = None


class AgentMemoryContextOut(BaseModel):
    memory_id: str
    memory_type: str
    memory_scope: str
    agent_id: str | None = None
    shared_from_agent_id: str | None = None
    share_grant_id: str | None = None
    source_task_id: str | None = None
    source_conversation_id: str | None = None
    source_message_id: str | None = None
    relevance_score: float
    relevance_explanation: str
    used: bool
    available: bool
    content_preview: str | None = None


class AgentMemoryShareCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    memory_id: str = Field(min_length=1, max_length=36)
    recipient_agent_id: str = Field(
        min_length=3,
        max_length=100,
        pattern=r"^[a-z][a-z0-9]*(?:[.-][a-z0-9]+)*$",
    )
    permitted_scope: Literal["planning_context"] = "planning_context"
    expires_at: datetime


class AgentMemoryShareGrantOut(BaseModel):
    id: str
    memory_id: str
    source_agent_id: str
    recipient_agent_id: str
    permitted_scope: Literal["planning_context"]
    source_registry_version: int
    recipient_registry_version: int
    created_at: datetime
    expires_at: datetime
    revoked_at: datetime | None
    status: Literal["active", "expired", "revoked", "stale", "unavailable"]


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
    agent_execution_id: str | None = None
    created_at: datetime


# --- Agent ---
class AgentPlanRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    objective: str = Field(min_length=3, max_length=2000)
    language: str = "en"
    agent_id: str | None = Field(default=None, min_length=3, max_length=100)
    task_type: Literal["auto", "general", "coding", "research", "desktop"] = "auto"
    required_capabilities: list[str] = Field(default_factory=list, max_length=12)
    privacy_ceiling: Literal["local_only", "cloud_allowed"] = "local_only"


class DecompositionPlanDecisionRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    plan_fingerprint: str = Field(min_length=64, max_length=64, pattern=r"^[0-9a-f]{64}$")
    decision: Literal["approve", "reject", "revoke"]


class DecompositionPlanReplanRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    plan_fingerprint: str = Field(min_length=64, max_length=64, pattern=r"^[0-9a-f]{64}$")
    request_key: str = Field(min_length=8, max_length=120, pattern=r"^[A-Za-z0-9_.:-]+$")
    reason: str = Field(min_length=3, max_length=500)


class AgentFailureRecoveryDecisionRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    decision: Literal["approve", "reject"]
    action: Literal["retry", "replacement_agent", "corrective_task", "replan", "human_intervention"]


class AgentFailureRecoveryActionOut(BaseModel):
    action: Literal["retry", "replacement_agent", "corrective_task", "replan", "human_intervention"]
    available: bool
    requires_approval: bool
    explanation: str


class AgentFailureRecoveryEventOut(BaseModel):
    id: str
    event_type: str
    detail: dict[str, Any]
    created_at: datetime


class AgentFailureRecoveryOut(BaseModel):
    id: str
    owner_id: str
    task_id: str
    plan_root_task_id: str | None
    source_job_id: str
    source_execution_id: str | None
    failure_fingerprint: str
    classification: Literal[
        "recoverable_application_failure",
        "agent_provider_unavailability",
        "permission_policy_rejection",
        "dependency_failure",
        "expired_execution_or_claim",
        "cancellation",
        "uncertain_external_side_effect",
    ]
    recommended_action: Literal[
        "retry", "replacement_agent", "corrective_task", "replan", "human_intervention",
    ]
    evidence: dict[str, Any]
    options: list[AgentFailureRecoveryActionOut]
    replacement_agents: list[dict[str, Any]]
    source_agent_id: str
    source_registry_version: int
    source_definition_fingerprint: str
    privacy_ceiling: Literal["local_only", "cloud_allowed"]
    source_plan_fingerprint: str
    status: Literal["proposed", "approved", "rejected", "admitted", "expired", "blocked"]
    approved_action: str
    admitted_task_id: str | None
    expires_at: datetime
    created_at: datetime
    decided_at: datetime | None
    history: list[AgentFailureRecoveryEventOut] = Field(default_factory=list)


class DecompositionPlanApprovalOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    owner_id: str
    root_task_id: str
    plan_fingerprint: str
    status: Literal["proposed", "approved", "rejected", "expired", "revoked"]
    expires_at: datetime
    created_at: datetime
    decided_at: datetime | None
    admission_request_id: str | None


class DecompositionPlanEventOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    owner_id: str
    root_task_id: str
    plan_fingerprint: str
    event_type: str
    detail_json: str
    created_at: datetime


class DecompositionPlanExecutionTaskOut(BaseModel):
    plan_task_id: str
    child_task_id: str | None = None
    execution_order: int
    assigned_agent_id: str
    registry_version: int
    status: Literal["pending", "running", "completed", "failed", "cancelled"]
    safe_failure_explanation: str | None = None


class DecompositionPlanExecutionOut(BaseModel):
    root_task_id: str
    plan_fingerprint: str
    approval_status: Literal["proposed", "approved", "rejected", "expired", "revoked"]
    orchestration_status: Literal[
        "not_started", "admitting", "queued", "running", "completed", "failed", "cancelled", "blocked",
    ]
    current_subtask_id: str | None = None
    safe_failure_explanation: str | None = None
    revision_number: int | None = None
    parent_task_id: str | None = None
    replan_reason: str | None = None
    change_summary: dict[str, Any] | None = None
    tasks: list[DecompositionPlanExecutionTaskOut]


class AgentTaskOut(ORMBase):
    id: str
    owner_id: str = "owner"
    agent_id: str = "orbit.generalist"
    registry_version: int = 1
    definition_fingerprint: str = ""
    privacy_ceiling: str = "local_only"
    routing_task_type: str = "legacy"
    routing_explanation: str = ""
    routing_rejections_json: str = "[]"
    decomposition_status: str = "not_required"
    decomposition_json: str = "[]"
    decomposition_fingerprint: str = ""
    memory_context_json: str = "[]"
    last_execution_id: str | None = None
    objective: str
    status: str
    steps_json: str
    result_summary: str
    requires_approval: bool
    created_at: datetime
    updated_at: datetime


class AgentDefinitionOut(BaseModel):
    agent_id: str
    display_name: str
    description: str
    role: str
    capabilities: list[str]
    allowed_tool_categories: list[str]
    provider_preference: str
    preferred_model: str | None
    enabled: bool
    version: int
    definition_fingerprint: str
    context_access: str
    memory_access: str = "none"
    task_specializations: list[str] = Field(default_factory=list)


class AgentExecutionOut(ORMBase):
    id: str
    owner_id: str
    agent_id: str
    registry_version: int
    definition_fingerprint: str
    privacy_ceiling: str
    parent_execution_id: str | None
    task_id: str
    job_id: str | None
    status: str
    error_classification: str
    created_at: datetime
    started_at: datetime | None
    completed_at: datetime | None


class AgentTaskExecutionJobRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    task_id: str = Field(min_length=1, max_length=36)
    approval_ids: list[str] = Field(default_factory=list, max_length=6)


class BackgroundJobOut(BaseModel):
    id: str
    job_type: str
    state: str
    created_at: datetime
    updated_at: datetime
    scheduled_at: datetime | None
    started_at: datetime | None
    completed_at: datetime | None
    attempt_count: int
    max_attempts: int
    next_retry_at: datetime | None
    lease_expires_at: datetime | None
    cancellation_requested_at: datetime | None = None
    error_classification: str
    error_summary: str
    idempotency_key: str


class JobWorkerHealthOut(BaseModel):
    state: str
    consecutive_errors: int
    last_error: str
    last_success_at: datetime | None
    last_poll_at: datetime | None
    recovery_pending: bool = False
    last_recovery_count: int = 0
    last_recovery_batches: int = 0
    last_reconciled_task_count: int = 0
    recovery_failures: int = 0
    last_recovery_error: str = ""
    execution_timeout_seconds: int = 900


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
    cancelled_background_jobs: int = 0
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
    agent_task_id: str | None = Field(default=None, min_length=36, max_length=36)
    agent_step_id: int | None = Field(default=None, ge=1, le=6)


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
    agent_task_id: str | None = None
    agent_step_id: int | None = None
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
