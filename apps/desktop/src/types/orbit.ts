export type NavSection =
  | "command"
  | "memory"
  | "agents"
  | "email"
  | "freelance"
  | "social"
  | "video"
  | "audit"
  | "settings";

export type OrbState = "idle" | "listening" | "thinking" | "speaking";
export type ChatLanguage = "en" | "hi" | "hinglish";
export type ChatLanguagePreference = ChatLanguage | "auto";
export type MemoryCategory = "fact" | "preference" | "project" | "contact" | "goal" | "rule" | "note";
export type MemoryScope = "user" | "project" | "task" | "agent";

export interface HealthResponse {
  status: string;
  service: string;
  version: string;
  database: string;
  ollama_available: boolean;
  ollama_models: string[];
  cloud_configured: boolean;
  ffmpeg_available: boolean;
}

export interface SecurityStatus {
  mode: "active" | "emergency_stopped" | string;
  reason: string;
  triggered_by: string;
  triggered_at: string | null;
  resumed_at: string | null;
  auth_mode: "local_loopback" | "token_required" | string;
  pending_approvals: number;
  active_policies: number;
}

export interface EmergencyStopResult {
  mode: string;
  reason: string;
  cancelled_agent_tasks: number;
  cancelled_approvals: number;
  triggered_at: string | null;
  audit_log_id: string;
}

export interface ApprovalRequest {
  id: string;
  action_type: string;
  zone: string;
  resource_summary: string;
  payload_json: string;
  action_hash: string;
  status: string;
  requested_by: string;
  agent_task_id?: string | null;
  agent_step_id?: number | null;
  decision_note: string;
  created_at: string;
  decided_at: string | null;
  consumed_at: string | null;
  expires_at: string;
}

export interface ApprovalRequestInput {
  action_type: string;
  resource_summary: string;
  payload: Record<string, unknown>;
  ttl_minutes?: number;
  agent_task_id?: string;
  agent_step_id?: number;
}

export interface SystemStats {
  os: string;
  cpu_percent: number;
  cpu_cores: number;
  ram_total_gb: number;
  ram_used_gb: number;
  ram_percent: number;
  disk_total_gb: number;
  disk_free_gb: number;
  disk_percent: number;
  uptime_seconds: number;
}

export interface MessageOut {
  id: string;
  conversation_id: string;
  role: "user" | "assistant" | "system";
  content: string;
  provider: string;
  model: string;
  latency_ms: number;
  created_at: string;
}

export interface ConversationOut {
  id: string;
  title: string;
  language: string;
  is_private: boolean;
  created_at: string;
  updated_at: string;
  message_count: number;
}

export interface ConversationDetailOut {
  id: string;
  title: string;
  language: string;
  is_private: boolean;
  created_at: string;
  updated_at: string;
  messages: MessageOut[];
}

export interface ChatResponse {
  conversation_id: string;
  language: ChatLanguage;
  is_private: boolean;
  user_message: MessageOut;
  assistant_message: MessageOut;
  provider_used: string;
  model_used: string;
  fallback_used: boolean;
  latency_ms: number;
  memories_used: number;
}

export interface ProviderInfo {
  name: string;
  kind: "local" | "cloud";
  available: boolean;
  models: string[];
  default_model: string;
  details: string;
}

export interface MemoryItem {
  id: string;
  memory_type: MemoryCategory;
  memory_scope: MemoryScope;
  agent_id: string | null;
  content: string;
  tags: string;
  importance: number;
  is_private: boolean;
  memory_key: string | null;
  source_conversation_id: string | null;
  source_message_id: string | null;
  source_task_id: string | null;
  created_at: string;
  updated_at: string;
  expires_at: string | null;
  revoked_at: string | null;
}

export interface AgentMemoryContext {
  memory_id: string;
  memory_type: MemoryCategory;
  memory_scope: MemoryScope;
  agent_id: string | null;
  shared_from_agent_id: string | null;
  share_grant_id: string | null;
  source_task_id: string | null;
  source_conversation_id: string | null;
  source_message_id: string | null;
  relevance_score: number;
  relevance_explanation: string;
  used: boolean;
  available: boolean;
  content_preview: string | null;
}

export interface AgentMemoryShareGrant {
  id: string;
  memory_id: string;
  source_agent_id: string;
  recipient_agent_id: string;
  permitted_scope: "planning_context";
  source_registry_version: number;
  recipient_registry_version: number;
  created_at: string;
  expires_at: string;
  revoked_at: string | null;
  status: "active" | "expired" | "revoked" | "stale" | "unavailable";
}

export interface AgentDefinition {
  agent_id: string;
  display_name: string;
  description: string;
  role: string;
  capabilities: string[];
  allowed_tool_categories: string[];
  provider_preference: string;
  preferred_model: string | null;
  enabled: boolean;
  version: number;
  definition_fingerprint: string;
  context_access: string;
  memory_access: "none" | "owner_memory";
  task_specializations: string[];
}

export interface ToolSpec {
  name: string;
  description: string;
  category: string;
  requires_approval: boolean;
  parameters: Record<string, string>;
}

export interface ToolExecution {
  id: string;
  tool_name: string;
  input_json: string;
  output_json: string;
  approval_status: string;
  execution_status: string;
  created_at: string;
}

export interface AgentTask {
  id: string;
  agent_id: string;
  registry_version: number;
  privacy_ceiling: string;
  objective: string;
  status: string;
  steps_json: string;
  result_summary: string;
  requires_approval: boolean;
  decomposition_status: string;
  decomposition_json: string;
  decomposition_fingerprint: string;
  memory_context_json: string;
  created_at: string;
  updated_at: string;
}

export interface DecompositionPlanApproval {
  id: string;
  owner_id: string;
  root_task_id: string;
  plan_fingerprint: string;
  status: "proposed" | "approved" | "rejected" | "expired" | "revoked";
  expires_at: string;
  created_at: string;
  decided_at: string | null;
  admission_request_id: string | null;
}

export interface DecompositionPlanExecutionTask {
  plan_task_id: string;
  child_task_id: string | null;
  execution_order: number;
  assigned_agent_id: string;
  registry_version: number;
  status: "pending" | "running" | "completed" | "failed" | "cancelled";
  safe_failure_explanation: string | null;
}

export interface DecompositionPlanExecution {
  root_task_id: string;
  plan_fingerprint: string;
  approval_status: "proposed" | "approved" | "rejected" | "expired" | "revoked";
  orchestration_status:
    | "not_started"
    | "admitting"
    | "queued"
    | "running"
    | "completed"
    | "failed"
    | "cancelled"
    | "blocked";
  current_subtask_id: string | null;
  safe_failure_explanation: string | null;
  revision_number: number | null;
  parent_task_id: string | null;
  replan_reason: string | null;
  change_summary: {
    added: Array<{ proposal_id: string; description: string }>;
    removed: Array<{ task_id: string; description: string }>;
    modified: Array<{ task_id: string; previous: string; proposed: string }>;
    retained: Array<{ task_id: string; description: string }>;
  } | null;
  tasks: DecompositionPlanExecutionTask[];
}

export type AgentRecoveryAction =
  | "retry"
  | "replacement_agent"
  | "corrective_task"
  | "replan"
  | "human_intervention";

export interface AgentFailureRecoveryOption {
  action: AgentRecoveryAction;
  available: boolean;
  requires_approval: boolean;
  explanation: string;
}

export interface AgentFailureRecovery {
  id: string;
  owner_id: string;
  task_id: string;
  plan_root_task_id: string | null;
  source_job_id: string;
  source_execution_id: string | null;
  failure_fingerprint: string;
  classification:
    | "recoverable_application_failure"
    | "agent_provider_unavailability"
    | "permission_policy_rejection"
    | "dependency_failure"
    | "expired_execution_or_claim"
    | "cancellation"
    | "uncertain_external_side_effect";
  recommended_action: AgentRecoveryAction;
  evidence: Record<string, unknown>;
  options: AgentFailureRecoveryOption[];
  replacement_agents: Array<{
    agent_id: string;
    registry_version: number;
    definition_fingerprint: string;
    effective_capabilities: string[];
    privacy_ceiling: string;
    explanation: string;
  }>;
  source_agent_id: string;
  source_registry_version: number;
  source_definition_fingerprint: string;
  privacy_ceiling: "local_only" | "cloud_allowed";
  source_plan_fingerprint: string;
  status: "proposed" | "approved" | "rejected" | "admitted" | "expired" | "blocked";
  approved_action: string;
  admitted_task_id: string | null;
  expires_at: string;
  created_at: string;
  decided_at: string | null;
  history: Array<{
    id: string;
    event_type: string;
    detail: Record<string, unknown>;
    created_at: string;
  }>;
}

export interface EmailDraft {
  id: string;
  to_address: string;
  subject: string;
  body: string;
  tone: string;
  category: string;
  status: string;
  created_at: string;
  updated_at: string;
}

export interface FreelanceLead {
  id: string;
  client_name: string;
  company: string;
  contact_email: string;
  source: string;
  project_title: string;
  budget_inr: number;
  status: string;
  score: number;
  notes: string;
  proposal_text: string;
  created_at: string;
  updated_at: string;
}

export interface IncomeEntry {
  id: string;
  source: string;
  description: string;
  amount_inr: number;
  status: string;
  recorded_at: string;
}

export interface SocialAccount {
  id: string;
  platform: string;
  handle: string;
  display_name: string;
  connection_status: string;
  notes: string;
  created_at: string;
}

export interface SocialPost {
  id: string;
  platform: string;
  title: string;
  content: string;
  hashtags: string;
  scheduled_for: string;
  status: string;
  created_at: string;
  updated_at: string;
}

export interface VideoProject {
  id: string;
  title: string;
  topic: string;
  platform: string;
  duration_seconds: number;
  language: string;
  script_text: string;
  scenes_json: string;
  status: string;
  output_path: string;
  render_log: string;
  created_at: string;
  updated_at: string;
}

export interface PairedDevice {
  id: string;
  device_name: string;
  platform: string;
  pairing_code: string;
  token_preview: string;
  permissions: string;
  is_active: boolean;
  created_at: string;
  last_seen_at: string | null;
}
