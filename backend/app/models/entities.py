from __future__ import annotations

import uuid
from datetime import datetime, timezone

from sqlalchemy import Boolean, DateTime, Float, ForeignKey, Index, Integer, String, Text, UniqueConstraint, text
from sqlalchemy.engine import Dialect
from sqlalchemy.orm import Mapped, mapped_column, relationship
from sqlalchemy.types import TypeDecorator

from app.core.database import Base


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _uuid() -> str:
    return str(uuid.uuid4())


class UTCDateTime(TypeDecorator[datetime]):
    """Round-trip UTC-aware datetimes over SQLite's timezone-naive DATETIME type.

    SQLite stores the UTC wall-clock value without a timezone marker. Existing ORBIT
    lease values were written as UTC, so reading naive values as UTC preserves those
    rows while keeping Python comparisons consistently aware.
    """

    impl = DateTime(timezone=True)
    cache_ok = True

    def process_bind_param(self, value: datetime | None, dialect: Dialect) -> datetime | None:
        if value is None:
            return None
        normalized = (
            value.replace(tzinfo=timezone.utc)
            if value.tzinfo is None
            else value.astimezone(timezone.utc)
        )
        return normalized.replace(tzinfo=None) if dialect.name == "sqlite" else normalized

    def process_result_value(self, value: datetime | None, _dialect: Dialect) -> datetime | None:
        if value is None:
            return None
        return value.replace(tzinfo=timezone.utc) if value.tzinfo is None else value.astimezone(timezone.utc)


class Conversation(Base):
    __tablename__ = "conversations"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    owner_id: Mapped[str] = mapped_column(String(80), default="owner", server_default=text("'owner'"), index=True)
    title: Mapped[str] = mapped_column(String(200), default="New Conversation")
    language: Mapped[str] = mapped_column(String(20), default="en")
    is_private: Mapped[bool] = mapped_column(Boolean, default=False, index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow, onupdate=_utcnow)

    messages: Mapped[list[Message]] = relationship(
        back_populates="conversation",
        cascade="all, delete-orphan",
        order_by="Message.created_at",
    )


class Message(Base):
    __tablename__ = "messages"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    conversation_id: Mapped[str] = mapped_column(
        String(36),
        ForeignKey("conversations.id", ondelete="CASCADE"),
        index=True,
    )
    role: Mapped[str] = mapped_column(String(20))  # user | assistant | system
    content: Mapped[str] = mapped_column(Text)
    provider: Mapped[str] = mapped_column(String(60), default="local")
    model: Mapped[str] = mapped_column(String(120), default="")
    latency_ms: Mapped[int] = mapped_column(Integer, default=0)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow)

    conversation: Mapped[Conversation] = relationship(back_populates="messages")


class Memory(Base):
    __tablename__ = "memories"
    __table_args__ = (
        Index("uq_memories_owner_type_key_private", "owner_id", "memory_type", "memory_key", "is_private", unique=True),
        Index("ix_memories_owner_scope_agent_active", "owner_id", "memory_scope", "agent_id", "revoked_at", "expires_at"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    owner_id: Mapped[str] = mapped_column(String(80), default="owner", server_default=text("'owner'"), index=True)
    memory_type: Mapped[str] = mapped_column(String(40), default="fact", index=True)
    memory_scope: Mapped[str] = mapped_column(String(20), default="user", server_default=text("'user'"), index=True)
    agent_id: Mapped[str | None] = mapped_column(String(100), nullable=True, index=True)
    content: Mapped[str] = mapped_column(Text)
    tags: Mapped[str] = mapped_column(String(300), default="")
    importance: Mapped[int] = mapped_column(Integer, default=3)  # 1..5
    is_private: Mapped[bool] = mapped_column(Boolean, default=True)
    memory_key: Mapped[str | None] = mapped_column(String(120), nullable=True)
    source_conversation_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    source_message_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    source_task_id: Mapped[str | None] = mapped_column(String(36), nullable=True, index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow, onupdate=_utcnow)
    expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    revoked_at: Mapped[datetime | None] = mapped_column(UTCDateTime(), nullable=True)


class AgentMemoryShareGrant(Base):
    """Owner-authorized, recipient-specific access to one immutable agent memory value."""

    __tablename__ = "agent_memory_share_grants"
    __table_args__ = (
        Index(
            "ix_agent_memory_shares_owner_recipient_active",
            "owner_id",
            "recipient_agent_id",
            "permitted_scope",
            "revoked_at",
            "expires_at",
        ),
        Index("ix_agent_memory_shares_owner_memory", "owner_id", "memory_id"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    owner_id: Mapped[str] = mapped_column(String(80), index=True)
    source_agent_id: Mapped[str] = mapped_column(String(100), index=True)
    recipient_agent_id: Mapped[str] = mapped_column(String(100), index=True)
    memory_id: Mapped[str] = mapped_column(String(36), index=True)
    memory_content_sha256: Mapped[str] = mapped_column(String(64))
    memory_is_private: Mapped[bool] = mapped_column(Boolean)
    permitted_scope: Mapped[str] = mapped_column(String(40), default="planning_context")
    source_registry_version: Mapped[int] = mapped_column(Integer)
    source_definition_fingerprint: Mapped[str] = mapped_column(String(64))
    recipient_registry_version: Mapped[int] = mapped_column(Integer)
    recipient_definition_fingerprint: Mapped[str] = mapped_column(String(64))
    expires_at: Mapped[datetime] = mapped_column(UTCDateTime())
    revoked_at: Mapped[datetime | None] = mapped_column(UTCDateTime(), nullable=True)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime(), default=_utcnow)


class AgentDefinitionVersion(Base):
    """Immutable persisted fingerprint for one controlled agent ID/version."""

    __tablename__ = "agent_definition_versions"

    agent_id: Mapped[str] = mapped_column(String(100), primary_key=True)
    version: Mapped[int] = mapped_column(Integer, primary_key=True)
    fingerprint: Mapped[str] = mapped_column(String(64))
    definition_json: Mapped[str] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow)


class ToolExecution(Base):
    __tablename__ = "tool_executions"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    tool_name: Mapped[str] = mapped_column(String(100), index=True)
    input_json: Mapped[str] = mapped_column(Text, default="{}")
    output_json: Mapped[str] = mapped_column(Text, default="{}")
    approval_status: Mapped[str] = mapped_column(String(30), default="auto")  # auto | pending | approved | denied
    execution_status: Mapped[str] = mapped_column(String(30), default="success")  # success | failed | blocked
    agent_execution_id: Mapped[str | None] = mapped_column(
        String(36),
        ForeignKey("agent_executions.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow)


class AgentTask(Base):
    __tablename__ = "agent_tasks"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    owner_id: Mapped[str] = mapped_column(String(80), default="owner", server_default=text("'owner'"), index=True)
    agent_id: Mapped[str] = mapped_column(String(100), default="orbit.generalist", server_default=text("'orbit.generalist'"), index=True)
    registry_version: Mapped[int] = mapped_column(Integer, default=1, server_default=text("1"))
    definition_fingerprint: Mapped[str] = mapped_column(String(64), default="", server_default=text("''"))
    privacy_ceiling: Mapped[str] = mapped_column(String(20), default="local_only", server_default=text("'local_only'"))
    routing_task_type: Mapped[str] = mapped_column(String(40), default="legacy", server_default=text("'legacy'"))
    routing_explanation: Mapped[str] = mapped_column(Text, default="", server_default=text("''"))
    routing_rejections_json: Mapped[str] = mapped_column(Text, default="[]", server_default=text("'[]'"))
    decomposition_status: Mapped[str] = mapped_column(String(30), default="not_required", server_default=text("'not_required'"))
    decomposition_json: Mapped[str] = mapped_column(Text, default="[]", server_default=text("'[]'"))
    decomposition_fingerprint: Mapped[str] = mapped_column(String(64), default="", server_default=text("''"))
    memory_context_json: Mapped[str] = mapped_column(Text, default="[]", server_default=text("'[]'"))
    objective: Mapped[str] = mapped_column(Text)
    status: Mapped[str] = mapped_column(String(30), default="planned", index=True)  # planned | awaiting_approval | running | completed | failed
    steps_json: Mapped[str] = mapped_column(Text, default="[]")
    result_summary: Mapped[str] = mapped_column(Text, default="")
    requires_approval: Mapped[bool] = mapped_column(Boolean, default=False)
    execution_owner_id: Mapped[str | None] = mapped_column(String(80), nullable=True, index=True)
    execution_token: Mapped[str | None] = mapped_column(String(80), nullable=True, index=True)
    execution_generation: Mapped[int] = mapped_column(Integer, default=0)
    execution_lease_expires_at: Mapped[datetime | None] = mapped_column(UTCDateTime(), nullable=True)
    last_execution_id: Mapped[str | None] = mapped_column(String(36), nullable=True, index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow, onupdate=_utcnow)


class AgentPlanApproval(Base):
    """Owner decision bound to one immutable decomposition snapshot."""

    __tablename__ = "agent_plan_approvals"
    __table_args__ = (
        UniqueConstraint("owner_id", "root_task_id", name="uq_agent_plan_approval_owner_task"),
        Index("ix_agent_plan_approvals_status_expiry", "status", "expires_at"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    owner_id: Mapped[str] = mapped_column(String(80), index=True)
    root_task_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("agent_tasks.id", ondelete="RESTRICT"), index=True
    )
    plan_fingerprint: Mapped[str] = mapped_column(String(64))
    binding_sha256: Mapped[str] = mapped_column(String(64))
    status: Mapped[str] = mapped_column(String(20), default="proposed", index=True)
    expires_at: Mapped[datetime] = mapped_column(UTCDateTime())
    admission_request_id: Mapped[str | None] = mapped_column(String(36), nullable=True, unique=True)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime(), default=_utcnow)
    decided_at: Mapped[datetime | None] = mapped_column(UTCDateTime(), nullable=True)


class AgentPlanEvent(Base):
    """Append-only lifecycle event for one owner-approved decomposition plan."""

    __tablename__ = "agent_plan_events"
    __table_args__ = (
        Index("ix_agent_plan_events_owner_task_created", "owner_id", "root_task_id", "created_at"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    approval_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("agent_plan_approvals.id", ondelete="RESTRICT"), index=True
    )
    owner_id: Mapped[str] = mapped_column(String(80), index=True)
    root_task_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("agent_tasks.id", ondelete="RESTRICT"), index=True
    )
    plan_fingerprint: Mapped[str] = mapped_column(String(64))
    event_type: Mapped[str] = mapped_column(String(30))
    detail_json: Mapped[str] = mapped_column(Text, default="{}")
    created_at: Mapped[datetime] = mapped_column(UTCDateTime(), default=_utcnow)


class AgentPlanRevision(Base):
    """Owner-scoped proposal reservation and immutable lineage for one plan revision."""

    __tablename__ = "agent_plan_revisions"
    __table_args__ = (
        UniqueConstraint("owner_id", "parent_task_id", "request_key", name="uq_agent_plan_revision_request"),
        UniqueConstraint("owner_id", "chain_root_task_id", "revision_number", name="uq_agent_plan_revision_version"),
        Index("ix_agent_plan_revisions_owner_parent", "owner_id", "parent_task_id", "created_at"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    owner_id: Mapped[str] = mapped_column(String(80), index=True)
    chain_root_task_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("agent_tasks.id", ondelete="RESTRICT"), index=True
    )
    parent_task_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("agent_tasks.id", ondelete="RESTRICT"), index=True
    )
    parent_objective_fingerprint: Mapped[str] = mapped_column(String(64))
    parent_approval_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("agent_plan_approvals.id", ondelete="RESTRICT"), index=True
    )
    revision_task_id: Mapped[str | None] = mapped_column(
        String(36), ForeignKey("agent_tasks.id", ondelete="RESTRICT"), nullable=True, unique=True
    )
    revision_number: Mapped[int] = mapped_column(Integer)
    request_key: Mapped[str] = mapped_column(String(120))
    request_fingerprint: Mapped[str] = mapped_column(String(64))
    parent_plan_fingerprint: Mapped[str] = mapped_column(String(64))
    plan_fingerprint: Mapped[str] = mapped_column(String(64), default="")
    verified_result_manifest_fingerprint: Mapped[str] = mapped_column(String(64))
    revision_context_fingerprint: Mapped[str] = mapped_column(String(64))
    deadline_at: Mapped[datetime] = mapped_column(UTCDateTime())
    reason: Mapped[str] = mapped_column(Text)
    change_summary_json: Mapped[str] = mapped_column(Text, default="{}")
    verified_result_manifest_json: Mapped[str] = mapped_column(Text, default="[]")
    status: Mapped[str] = mapped_column(String(20), default="generating", index=True)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime(), default=_utcnow)


class AgentExecution(Base):
    """Persisted logical identity for one synchronous or background agent run."""

    __tablename__ = "agent_executions"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    owner_id: Mapped[str] = mapped_column(String(80), index=True)
    agent_id: Mapped[str] = mapped_column(String(100), index=True)
    registry_version: Mapped[int] = mapped_column(Integer)
    definition_fingerprint: Mapped[str] = mapped_column(String(64), default="")
    privacy_ceiling: Mapped[str] = mapped_column(String(20), default="local_only")
    parent_execution_id: Mapped[str | None] = mapped_column(String(36), nullable=True, index=True)
    root_execution_id: Mapped[str | None] = mapped_column(
        String(36), ForeignKey("agent_executions.id", ondelete="RESTRICT"), nullable=True, index=True
    )
    delegation_depth: Mapped[int] = mapped_column(Integer, default=0, server_default=text("0"))
    task_id: Mapped[str] = mapped_column(String(36), index=True)
    job_id: Mapped[str | None] = mapped_column(String(36), nullable=True, index=True)
    status: Mapped[str] = mapped_column(String(20), default="running", index=True)
    checkpoint_version: Mapped[int] = mapped_column(Integer, default=0, server_default=text("0"))
    ownership_generation: Mapped[int] = mapped_column(Integer, default=0, server_default=text("0"))
    error_classification: Mapped[str] = mapped_column(String(60), default="")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow)
    # SQLite removes timezone metadata from ordinary DateTime columns. Parent
    # resumption compares this persisted value to an aware UTC deadline, so keep
    # its existing UTC wall-clock representation but restore UTC on reads.
    started_at: Mapped[datetime | None] = mapped_column(UTCDateTime(), nullable=True)
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class AgentExecutionCheckpoint(Base):
    """Append-only cursor for safely resuming one logical agent execution."""

    __tablename__ = "agent_execution_checkpoints"
    __table_args__ = (
        Index("uq_agent_execution_checkpoint_version", "execution_id", "version", unique=True),
        Index("ix_agent_execution_checkpoint_owner_job", "owner_id", "job_id", "execution_id"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    owner_id: Mapped[str] = mapped_column(String(80), index=True)
    job_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("background_jobs.id", ondelete="RESTRICT"), index=True
    )
    task_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("agent_tasks.id", ondelete="RESTRICT"), index=True
    )
    execution_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("agent_executions.id", ondelete="RESTRICT"), index=True
    )
    version: Mapped[int] = mapped_column(Integer)
    ownership_generation: Mapped[int] = mapped_column(Integer)
    reservation_generation: Mapped[int] = mapped_column(Integer)
    phase: Mapped[str] = mapped_column(String(30))  # ready | attempt_started | dispatching | step_completed | waiting_child | terminal
    next_step_index: Mapped[int] = mapped_column(Integer, default=0)
    active_step_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    task_steps_sha256: Mapped[str] = mapped_column(String(64))
    delegation_request_id: Mapped[str | None] = mapped_column(
        String(36), ForeignKey("agent_delegation_requests.id", ondelete="RESTRICT"), nullable=True, index=True
    )
    created_at: Mapped[datetime] = mapped_column(UTCDateTime(), default=_utcnow)


class AgentDelegationRequest(Base):
    """Immutable idempotency record for one server-authorized child admission batch."""

    __tablename__ = "agent_delegation_requests"
    __table_args__ = (
        UniqueConstraint(
            "owner_id", "parent_execution_id", "parent_step_id", "request_key",
            name="uq_agent_delegation_request_key",
        ),
        UniqueConstraint(
            "parent_execution_id", "parent_checkpoint_version", "parent_step_id",
            name="uq_agent_delegation_parent_checkpoint_step",
        ),
        Index("ix_agent_delegation_requests_owner_parent", "owner_id", "parent_execution_id"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    owner_id: Mapped[str] = mapped_column(String(80), index=True)
    parent_execution_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("agent_executions.id", ondelete="RESTRICT"), index=True
    )
    parent_task_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("agent_tasks.id", ondelete="RESTRICT"), index=True
    )
    parent_job_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("background_jobs.id", ondelete="RESTRICT"), index=True
    )
    parent_step_id: Mapped[int] = mapped_column(Integer)
    parent_checkpoint_version: Mapped[int] = mapped_column(Integer)
    request_key: Mapped[str] = mapped_column(String(120))
    request_hash: Mapped[str] = mapped_column(String(64))
    child_count: Mapped[int] = mapped_column(Integer)
    # Additive M1.5 identity pin. NULL on legacy rows that predate this guarantee;
    # admission/replay must fail closed for those rows instead of inferring IDs.
    child_manifest_json: Mapped[str | None] = mapped_column(Text, nullable=True)
    status: Mapped[str] = mapped_column(String(30), default="admitted")
    created_at: Mapped[datetime] = mapped_column(UTCDateTime(), default=_utcnow)


class AgentDelegation(Base):
    """Canonical, owner-scoped lineage edge for one admitted child (not yet dispatchable)."""

    __tablename__ = "agent_delegations"
    __table_args__ = (
        UniqueConstraint("request_id", "child_ordinal", name="uq_agent_delegation_request_ordinal"),
        UniqueConstraint("child_task_id", name="uq_agent_delegation_child_task"),
        UniqueConstraint("child_job_id", name="uq_agent_delegation_child_job"),
        UniqueConstraint("child_execution_id", name="uq_agent_delegation_child_execution"),
        Index("ix_agent_delegations_owner_parent_status", "owner_id", "parent_execution_id", "status"),
        Index("ix_agent_delegations_root_status", "root_execution_id", "status"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    owner_id: Mapped[str] = mapped_column(String(80), index=True)
    request_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("agent_delegation_requests.id", ondelete="RESTRICT"), index=True
    )
    child_ordinal: Mapped[int] = mapped_column(Integer)
    root_execution_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("agent_executions.id", ondelete="RESTRICT"), index=True
    )
    parent_execution_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("agent_executions.id", ondelete="RESTRICT"), index=True
    )
    parent_task_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("agent_tasks.id", ondelete="RESTRICT"), index=True
    )
    parent_step_id: Mapped[int] = mapped_column(Integer)
    parent_checkpoint_version: Mapped[int] = mapped_column(Integer)
    child_task_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("agent_tasks.id", ondelete="RESTRICT"), index=True
    )
    child_job_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("background_jobs.id", ondelete="RESTRICT"), index=True
    )
    child_execution_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("agent_executions.id", ondelete="RESTRICT"), index=True
    )
    child_agent_id: Mapped[str] = mapped_column(String(100))
    definition_version: Mapped[int] = mapped_column(Integer)
    definition_fingerprint: Mapped[str] = mapped_column(String(64))
    depth: Mapped[int] = mapped_column(Integer)
    effective_tool_categories_json: Mapped[str] = mapped_column(Text)
    effective_tool_ids_json: Mapped[str] = mapped_column(Text)
    provider_preference: Mapped[str] = mapped_column(String(20))
    privacy_ceiling: Mapped[str] = mapped_column(String(20))
    context_access: Mapped[str] = mapped_column(String(20), default="none", server_default=text("'none'"))
    context_grant_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    status: Mapped[str] = mapped_column(String(30), default="admitted")
    created_at: Mapped[datetime] = mapped_column(UTCDateTime(), default=_utcnow)


class AgentParentResume(Base):
    """Durable, idempotent intent/outcome for resuming one yielded parent batch."""

    __tablename__ = "agent_parent_resumes"
    __table_args__ = (
        UniqueConstraint("request_id", name="uq_agent_parent_resume_request"),
        UniqueConstraint(
            "parent_execution_id", "yield_checkpoint_version",
            name="uq_agent_parent_resume_checkpoint",
        ),
        Index("ix_agent_parent_resumes_state_updated", "state", "updated_at"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    owner_id: Mapped[str] = mapped_column(String(80), index=True)
    request_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("agent_delegation_requests.id", ondelete="RESTRICT"), index=True
    )
    parent_execution_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("agent_executions.id", ondelete="RESTRICT"), index=True
    )
    parent_task_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("agent_tasks.id", ondelete="RESTRICT"), index=True
    )
    parent_job_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("background_jobs.id", ondelete="RESTRICT"), index=True
    )
    yield_checkpoint_version: Mapped[int] = mapped_column(Integer)
    result_manifest_json: Mapped[str] = mapped_column(Text)
    result_digest: Mapped[str] = mapped_column(String(64))
    state: Mapped[str] = mapped_column(String(20), default="queued", index=True)
    worker_generation: Mapped[int] = mapped_column(Integer, default=0)
    resume_checkpoint_version: Mapped[int | None] = mapped_column(Integer, nullable=True)
    error_classification: Mapped[str] = mapped_column(String(60), default="")
    created_at: Mapped[datetime] = mapped_column(UTCDateTime(), default=_utcnow)
    updated_at: Mapped[datetime] = mapped_column(UTCDateTime(), default=_utcnow, onupdate=_utcnow)
    completed_at: Mapped[datetime | None] = mapped_column(UTCDateTime(), nullable=True)


class AgentDelegationJobClaim(Base):
    """Fenced reservation for an admitted child job; it does not execute the job."""

    __tablename__ = "agent_delegation_job_claims"

    job_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("background_jobs.id", ondelete="RESTRICT"), primary_key=True
    )
    owner_id: Mapped[str] = mapped_column(String(80), index=True)
    request_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("agent_delegation_requests.id", ondelete="RESTRICT"), index=True
    )
    delegation_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("agent_delegations.id", ondelete="RESTRICT"), index=True
    )
    task_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("agent_tasks.id", ondelete="RESTRICT"), index=True
    )
    execution_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("agent_executions.id", ondelete="RESTRICT"), index=True
    )
    claim_token: Mapped[str] = mapped_column(String(36), unique=True, index=True)
    claim_generation: Mapped[int] = mapped_column(Integer)
    lease_expires_at: Mapped[datetime] = mapped_column(UTCDateTime())
    authorized_at: Mapped[datetime | None] = mapped_column(UTCDateTime(), nullable=True)
    authorized_claim_token: Mapped[str | None] = mapped_column(String(36), nullable=True)
    authorized_claim_generation: Mapped[int | None] = mapped_column(Integer, nullable=True)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime(), default=_utcnow)
    updated_at: Mapped[datetime] = mapped_column(UTCDateTime(), default=_utcnow, onupdate=_utcnow)


class BackgroundJob(Base):
    """Durable, owner-scoped work request claimed by the local worker."""

    __tablename__ = "background_jobs"
    __table_args__ = (
        Index("uq_background_jobs_owner_idempotency", "owner_id", "idempotency_key", unique=True),
        Index(
            "uq_background_jobs_active_resource",
            "owner_id",
            "job_type",
            "resource_key",
            unique=True,
            sqlite_where=text("state IN ('queued', 'running', 'retry_wait', 'waiting_children') AND resource_key <> ''"),
        ),
        Index("ix_background_jobs_claim", "state", "scheduled_at", "next_retry_at"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    owner_id: Mapped[str] = mapped_column(String(80), index=True)
    job_type: Mapped[str] = mapped_column(String(80), index=True)
    resource_key: Mapped[str] = mapped_column(String(120), default="")
    input_json: Mapped[str] = mapped_column(Text, default="{}")
    state: Mapped[str] = mapped_column(String(20), default="queued", index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow, onupdate=_utcnow)
    scheduled_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    attempt_count: Mapped[int] = mapped_column(Integer, default=0)
    max_attempts: Mapped[int] = mapped_column(Integer, default=3)
    next_retry_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    lease_expires_at: Mapped[datetime | None] = mapped_column(UTCDateTime(), nullable=True)
    cancellation_requested_at: Mapped[datetime | None] = mapped_column(UTCDateTime(), nullable=True)
    worker_token: Mapped[str | None] = mapped_column(String(80), nullable=True, index=True)
    ownership_generation: Mapped[int] = mapped_column(Integer, default=0)
    retry_safe: Mapped[bool] = mapped_column(Boolean, default=False)
    error_classification: Mapped[str] = mapped_column(String(60), default="")
    error_summary: Mapped[str] = mapped_column(String(500), default="")
    idempotency_key: Mapped[str] = mapped_column(String(120))


class BackgroundJobEvent(Base):
    """Redacted append-only lifecycle audit for background jobs."""

    __tablename__ = "background_job_events"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    job_id: Mapped[str] = mapped_column(String(36), index=True)
    owner_id: Mapped[str] = mapped_column(String(80), index=True)
    event_type: Mapped[str] = mapped_column(String(60))
    detail: Mapped[str] = mapped_column(String(300), default="")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow)


class AgentFailureRecovery(Base):
    """Owner-scoped, bounded recovery assessment and explicit admission state."""

    __tablename__ = "agent_failure_recoveries"
    __table_args__ = (
        UniqueConstraint(
            "owner_id", "task_id", "failure_fingerprint",
            name="uq_agent_failure_recovery_fingerprint",
        ),
        Index("ix_agent_failure_recoveries_owner_task", "owner_id", "task_id", "created_at"),
        Index("ix_agent_failure_recoveries_status_expiry", "status", "expires_at"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    owner_id: Mapped[str] = mapped_column(String(80), index=True)
    task_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("agent_tasks.id", ondelete="RESTRICT"), index=True
    )
    plan_root_task_id: Mapped[str | None] = mapped_column(
        String(36), ForeignKey("agent_tasks.id", ondelete="RESTRICT"), nullable=True, index=True
    )
    source_job_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("background_jobs.id", ondelete="RESTRICT"), index=True
    )
    source_execution_id: Mapped[str | None] = mapped_column(
        String(36), ForeignKey("agent_executions.id", ondelete="RESTRICT"), nullable=True, index=True
    )
    failure_fingerprint: Mapped[str] = mapped_column(String(64))
    classification: Mapped[str] = mapped_column(String(50))
    recommended_action: Mapped[str] = mapped_column(String(32))
    evidence_json: Mapped[str] = mapped_column(Text, default="{}")
    options_json: Mapped[str] = mapped_column(Text, default="[]")
    replacement_agents_json: Mapped[str] = mapped_column(Text, default="[]")
    source_agent_id: Mapped[str] = mapped_column(String(100))
    source_registry_version: Mapped[int] = mapped_column(Integer)
    source_definition_fingerprint: Mapped[str] = mapped_column(String(64))
    privacy_ceiling: Mapped[str] = mapped_column(String(20))
    source_plan_fingerprint: Mapped[str] = mapped_column(String(64), default="")
    status: Mapped[str] = mapped_column(String(20), default="proposed", index=True)
    approved_action: Mapped[str] = mapped_column(String(32), default="")
    admitted_task_id: Mapped[str | None] = mapped_column(
        String(36), ForeignKey("agent_tasks.id", ondelete="RESTRICT"), nullable=True, unique=True
    )
    expires_at: Mapped[datetime] = mapped_column(UTCDateTime())
    created_at: Mapped[datetime] = mapped_column(UTCDateTime(), default=_utcnow)
    decided_at: Mapped[datetime | None] = mapped_column(UTCDateTime(), nullable=True)


class AgentFailureRecoveryEvent(Base):
    """Append-only recovery decision and admission history without failure content."""

    __tablename__ = "agent_failure_recovery_events"
    __table_args__ = (
        Index("ix_agent_failure_recovery_events_owner_recovery", "owner_id", "recovery_id", "created_at"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    recovery_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("agent_failure_recoveries.id", ondelete="RESTRICT"), index=True
    )
    owner_id: Mapped[str] = mapped_column(String(80), index=True)
    event_type: Mapped[str] = mapped_column(String(40))
    detail_json: Mapped[str] = mapped_column(Text, default="{}")
    created_at: Mapped[datetime] = mapped_column(UTCDateTime(), default=_utcnow)


class EmailDraft(Base):
    __tablename__ = "email_drafts"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    to_address: Mapped[str] = mapped_column(String(255), default="")
    subject: Mapped[str] = mapped_column(String(300), default="")
    body: Mapped[str] = mapped_column(Text, default="")
    tone: Mapped[str] = mapped_column(String(40), default="professional")
    category: Mapped[str] = mapped_column(String(40), default="general")  # general | outreach | reply | follow_up
    status: Mapped[str] = mapped_column(String(30), default="draft")  # draft | approved | sent | archived
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow, onupdate=_utcnow)


class FreelanceLead(Base):
    __tablename__ = "freelance_leads"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    client_name: Mapped[str] = mapped_column(String(200))
    company: Mapped[str] = mapped_column(String(200), default="")
    contact_email: Mapped[str] = mapped_column(String(255), default="")
    source: Mapped[str] = mapped_column(String(100), default="LinkedIn")
    project_title: Mapped[str] = mapped_column(String(300), default="")
    budget_inr: Mapped[float] = mapped_column(Float, default=0.0)
    status: Mapped[str] = mapped_column(String(40), default="lead", index=True)  # lead | contacted | proposal_sent | won | lost
    score: Mapped[int] = mapped_column(Integer, default=50)
    notes: Mapped[str] = mapped_column(Text, default="")
    proposal_text: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow, onupdate=_utcnow)


class IncomeEntry(Base):
    __tablename__ = "income_entries"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    source: Mapped[str] = mapped_column(String(200))
    description: Mapped[str] = mapped_column(String(300), default="")
    amount_inr: Mapped[float] = mapped_column(Float, default=0.0)
    status: Mapped[str] = mapped_column(String(30), default="received")  # expected | invoiced | received
    recorded_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow)


class SocialAccount(Base):
    __tablename__ = "social_accounts"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    platform: Mapped[str] = mapped_column(String(40))  # linkedin | x | instagram | youtube | github
    handle: Mapped[str] = mapped_column(String(120))
    display_name: Mapped[str] = mapped_column(String(200), default="")
    connection_status: Mapped[str] = mapped_column(String(30), default="configured_local")  # configured_local | connected | disconnected
    notes: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow)


class SocialPost(Base):
    __tablename__ = "social_posts"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    platform: Mapped[str] = mapped_column(String(40), default="linkedin")
    title: Mapped[str] = mapped_column(String(250), default="")
    content: Mapped[str] = mapped_column(Text, default="")
    hashtags: Mapped[str] = mapped_column(String(300), default="")
    scheduled_for: Mapped[str] = mapped_column(String(60), default="")
    status: Mapped[str] = mapped_column(String(30), default="draft")  # draft | approved | scheduled | published
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow, onupdate=_utcnow)


class VideoProject(Base):
    __tablename__ = "video_projects"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    title: Mapped[str] = mapped_column(String(250))
    topic: Mapped[str] = mapped_column(Text, default="")
    platform: Mapped[str] = mapped_column(String(40), default="youtube_shorts")  # youtube | youtube_shorts | instagram_reel | linkedin
    duration_seconds: Mapped[int] = mapped_column(Integer, default=45)
    language: Mapped[str] = mapped_column(String(20), default="en")
    script_text: Mapped[str] = mapped_column(Text, default="")
    scenes_json: Mapped[str] = mapped_column(Text, default="[]")
    status: Mapped[str] = mapped_column(String(30), default="draft")  # draft | scripted | rendering | rendered | failed
    output_path: Mapped[str] = mapped_column(String(500), default="")
    render_log: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow, onupdate=_utcnow)


class PairedDevice(Base):
    __tablename__ = "paired_devices"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    device_name: Mapped[str] = mapped_column(String(120))
    platform: Mapped[str] = mapped_column(String(40), default="android")
    pairing_code: Mapped[str] = mapped_column(String(64), unique=True, index=True)
    token_preview: Mapped[str] = mapped_column(String(24), default="")
    token_hash: Mapped[str | None] = mapped_column(String(64), unique=True, index=True, nullable=True)
    permissions: Mapped[str] = mapped_column(String(300), default="chat,voice,memory_read")
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow)
    last_seen_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class SystemControlState(Base):
    """Singleton persisted global Emergency Stop / runtime control state."""

    __tablename__ = "system_control_state"

    id: Mapped[str] = mapped_column(String(24), primary_key=True, default="global")
    mode: Mapped[str] = mapped_column(String(30), default="active")  # active | emergency_stopped
    reason: Mapped[str] = mapped_column(Text, default="")
    triggered_by: Mapped[str] = mapped_column(String(120), default="")
    triggered_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    resumed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow, onupdate=_utcnow)


class ApprovalRequest(Base):
    """Single-use, payload-bound approval request for Yellow Zone operations."""

    __tablename__ = "approval_requests"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    action_type: Mapped[str] = mapped_column(String(100), index=True)
    zone: Mapped[str] = mapped_column(String(20), default="yellow")
    resource_summary: Mapped[str] = mapped_column(String(300), default="")
    payload_json: Mapped[str] = mapped_column(Text, default="{}")
    action_hash: Mapped[str] = mapped_column(String(64), index=True)
    status: Mapped[str] = mapped_column(String(30), default="pending", index=True)  # pending | approved | consumed | denied | cancelled | expired
    requested_by: Mapped[str] = mapped_column(String(120), default="system")
    owner_id: Mapped[str] = mapped_column(String(80), default="owner", index=True)
    agent_task_id: Mapped[str | None] = mapped_column(String(36), nullable=True, index=True)
    agent_step_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    decision_note: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow)
    decided_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    consumed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class DailyPolicyLimit(Base):
    """Reusable, revocable, atomically enforced daily quota for approved Yellow Zone actions."""

    __tablename__ = "daily_policy_limits"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    action_type: Mapped[str] = mapped_column(String(100), unique=True, index=True)
    max_per_day: Mapped[int] = mapped_column(Integer, default=0)
    used_today: Mapped[int] = mapped_column(Integer, default=0)
    quota_date: Mapped[str] = mapped_column(String(10), default="")  # YYYY-MM-DD (UTC)
    enabled: Mapped[bool] = mapped_column(Boolean, default=False)
    notes: Mapped[str] = mapped_column(Text, default="")
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow, onupdate=_utcnow)
