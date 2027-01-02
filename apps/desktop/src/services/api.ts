import type {
  AgentTask,
  AgentFailureRecovery,
  AgentRecoveryAction,
  AgentDefinition,
  AgentMemoryContext,
  AgentMemoryShareGrant,
  ApprovalRequest,
  DecompositionPlanExecution,
  ApprovalRequestInput,
  ChatResponse,
  ChatLanguagePreference,
  ConversationDetailOut,
  ConversationOut,
  DecompositionPlanApproval,
  EmergencyStopResult,
  EmailDraft,
  FreelanceLead,
  HealthResponse,
  IncomeEntry,
  MemoryItem,
  MemoryCategory,
  MemoryScope,
  PairedDevice,
  ProviderInfo,
  SecurityStatus,
  SocialAccount,
  SocialPost,
  SystemStats,
  ToolExecution,
  ToolSpec,
  VideoProject,
} from "../types/orbit";
import type { ScreenCaptureReceipt } from "./screenCapture";

const DEFAULT_API_BASE = "http://127.0.0.1:8000/api/v1";
export const API_BASE = (import.meta.env.VITE_ORBIT_API_BASE?.trim() || DEFAULT_API_BASE).replace(/\/+$/, "");
export const API_ERROR_EVENT = "orbit-api-error";

export class ApiError extends Error {
  constructor(
    message: string,
    readonly status: number | null = null
  ) {
    super(message);
    this.name = "ApiError";
  }
}

let apiToken: string | null = null;

export function setApiToken(token: string | null): void {
  apiToken = token?.trim() || null;
}

function publishApiError(error: ApiError): void {
  if (typeof window !== "undefined") {
    window.dispatchEvent(
      new CustomEvent(API_ERROR_EVENT, {
        detail: { status: error.status, message: error.message },
      })
    );
  }
}

async function request<T>(path: string, init?: RequestInit): Promise<T> {
  const headers = new Headers(init?.headers);
  if (init?.body && !headers.has("Content-Type")) {
    headers.set("Content-Type", "application/json");
  }
  if (apiToken) {
    headers.set("Authorization", `Bearer ${apiToken}`);
  }

  let res: Response;
  try {
    res = await fetch(`${API_BASE}${path}`, { ...init, headers });
  } catch {
    if (init?.signal?.aborted) throw new DOMException("The request was cancelled.", "AbortError");
    const error = new ApiError(
      `Cannot connect to the ORBIT backend at ${API_BASE}. Check that the backend is running and the URL is correct.`
    );
    publishApiError(error);
    throw error;
  }

  let text: string;
  try {
    text = await res.text();
  } catch {
    if (init?.signal?.aborted) throw new DOMException("The request was cancelled.", "AbortError");
    const error = new ApiError("The ORBIT backend connection ended before its response could be read.", res.status);
    publishApiError(error);
    throw error;
  }
  let body: unknown = null;
  if (text) {
    try {
      body = JSON.parse(text) as unknown;
    } catch {
      body = null;
    }
  }
  if (!res.ok) {
    const detail =
      typeof body === "object" && body !== null && "detail" in body && typeof body.detail === "string"
        ? body.detail
        : `ORBIT request failed with HTTP ${res.status}.`;
    const error = new ApiError(detail, res.status);
    publishApiError(error);
    throw error;
  }
  if (body === null) {
    const error = new ApiError("The ORBIT backend returned an invalid or empty JSON response.", res.status);
    publishApiError(error);
    throw error;
  }
  return body as T;
}

export const orbitApi = {
  setApiToken,

  // Security
  securityStatus: () => request<SecurityStatus>("/security/status"),
  emergencyStop: (reason: string) =>
    request<EmergencyStopResult>("/security/emergency-stop", {
      method: "POST",
      body: JSON.stringify({ reason }),
    }),
  resumeOperations: (reason: string) =>
    request<SecurityStatus>("/security/resume", {
      method: "POST",
      body: JSON.stringify({ confirm_resume: true, reason }),
    }),
  listApprovals: (status = "") => {
    const params = new URLSearchParams();
    if (status) params.set("status", status);
    const query = params.toString();
    return request<ApprovalRequest[]>(`/security/approvals${query ? `?${query}` : ""}`);
  },
  createApprovalRequest: (payload: ApprovalRequestInput) =>
    request<ApprovalRequest>("/security/approvals", {
      method: "POST",
      body: JSON.stringify(payload),
    }),
  decideApproval: (id: string, decision: "approve" | "deny", decision_note = "") =>
    request<ApprovalRequest>(`/security/approvals/${encodeURIComponent(id)}/${decision}`, {
      method: "POST",
      body: JSON.stringify({ decision_note }),
    }),

  // Health & System
  health: () => request<HealthResponse>("/health"),
  systemStats: () => request<SystemStats>("/system/stats"),
  providers: () => request<ProviderInfo[]>("/providers"),

  // Chat & Conversations
  sendChat: (payload: {
    message: string;
    conversation_id?: string | null;
    preference?: string;
    model?: string | null;
    language?: ChatLanguagePreference;
    include_memory?: boolean;
    is_private?: boolean;
  }, signal?: AbortSignal) =>
    request<ChatResponse>("/chat", { method: "POST", body: JSON.stringify(payload), signal }),
  captureScreen: (image: Blob, signal?: AbortSignal) =>
    request<ScreenCaptureReceipt>("/screen/capture", {
      method: "POST",
      headers: { "Content-Type": "image/jpeg" },
      body: image,
      signal,
    }),
  listConversations: () => request<ConversationOut[]>("/conversations"),
  getConversation: (id: string) => request<ConversationDetailOut>(`/conversations/${id}`),
  deleteConversation: (id: string) => request(`/conversations/${id}`, { method: "DELETE" }),

  // Memory
  listMemories: (q = "", memoryType = "") => {
    const params = new URLSearchParams();
    if (q) params.set("q", q);
    if (memoryType) params.set("memory_type", memoryType);
    const qs = params.toString();
    return request<MemoryItem[]>(`/memory${qs ? `?${qs}` : ""}`);
  },
  createMemory: (payload: {
    memory_type: MemoryCategory;
    memory_scope: MemoryScope;
    agent_id: string | null;
    source_task_id: string | null;
    content: string;
    tags: string;
    importance: number;
    is_private: boolean;
  }) => request<MemoryItem>("/memory", { method: "POST", body: JSON.stringify(payload) }),
  updateMemory: (id: string, payload: Partial<Pick<MemoryItem, "memory_type" | "memory_scope" | "agent_id" | "source_task_id" | "expires_at" | "content" | "tags" | "importance" | "is_private">>) =>
    request<MemoryItem>(`/memory/${encodeURIComponent(id)}`, { method: "PATCH", body: JSON.stringify(payload) }),
  revokeMemory: (id: string) =>
    request<MemoryItem>(`/memory/${encodeURIComponent(id)}/revoke`, { method: "POST" }),
  listAgentMemoryShares: () => request<AgentMemoryShareGrant[]>("/memory/shares"),
  createAgentMemoryShare: (payload: {
    memory_id: string;
    recipient_agent_id: string;
    permitted_scope: "planning_context";
    expires_at: string;
  }) => request<AgentMemoryShareGrant>("/memory/shares", {
    method: "POST",
    body: JSON.stringify(payload),
  }),
  revokeAgentMemoryShare: (id: string) =>
    request<AgentMemoryShareGrant>(`/memory/shares/${encodeURIComponent(id)}/revoke`, { method: "POST" }),
  deleteMemory: (id: string) => request(`/memory/${id}`, { method: "DELETE" }),

  // Tools & Agents
  listAgents: () => request<AgentDefinition[]>("/agent/registry"),
  listTools: () => request<ToolSpec[]>("/tools"),
  toolHistory: () => request<ToolExecution[]>("/tools/history"),
  executeTool: (tool_name: string, argumentsMap: Record<string, unknown> = {}, approvalId?: string) =>
    request<ToolExecution>("/tools/execute", {
      method: "POST",
      body: JSON.stringify({ tool_name, arguments: argumentsMap, approval_id: approvalId }),
    }),
  listAgentTasks: () => request<AgentTask[]>("/agent/tasks"),
  getAgentTaskMemoryContext: (taskId: string) =>
    request<AgentMemoryContext[]>(`/agent/tasks/${encodeURIComponent(taskId)}/memory-context`),
  createAgentPlan: (objective: string, language = "en") =>
    request<AgentTask>("/agent/plan", {
      method: "POST",
      body: JSON.stringify({ objective, language }),
    }),
  executeAgentTask: (id: string, approvalIds: string[] = []) => {
    const params = new URLSearchParams();
    approvalIds.forEach((approvalId) => params.append("approval_ids", approvalId));
    const query = params.toString();
    return request<AgentTask>(`/agent/tasks/${encodeURIComponent(id)}/execute${query ? `?${query}` : ""}`, {
      method: "POST",
    });
  },
  decideDecompositionPlan: (
    taskId: string,
    planFingerprint: string,
    decision: "approve" | "reject" | "revoke"
  ) =>
    request<DecompositionPlanApproval>(`/agent/tasks/${encodeURIComponent(taskId)}/decomposition/decision`, {
      method: "POST",
      body: JSON.stringify({ plan_fingerprint: planFingerprint, decision }),
    }),
  proposeAgentPlanRevision: (
    taskId: string,
    planFingerprint: string,
    requestKey: string,
    reason: string
  ) =>
    request<AgentTask>(`/agent/tasks/${encodeURIComponent(taskId)}/decomposition/replan`, {
      method: "POST",
      body: JSON.stringify({
        plan_fingerprint: planFingerprint,
        request_key: requestKey,
        reason,
      }),
    }),
  getAgentPlanExecutionStatus: (taskId: string) =>
    request<DecompositionPlanExecution>(
      `/agent/tasks/${encodeURIComponent(taskId)}/decomposition/status`
    ),
  assessAgentFailure: (taskId: string) =>
    request<AgentFailureRecovery>(
      `/agent/tasks/${encodeURIComponent(taskId)}/recoveries/assess`,
      { method: "POST" }
    ),
  getAgentFailureRecoveries: (taskId: string) =>
    request<AgentFailureRecovery[]>(
      `/agent/tasks/${encodeURIComponent(taskId)}/recoveries`
    ),
  decideAgentFailureRecovery: (
    recoveryId: string,
    decision: "approve" | "reject",
    action: AgentRecoveryAction
  ) =>
    request<AgentFailureRecovery>(`/agent/recoveries/${encodeURIComponent(recoveryId)}/decision`, {
      method: "POST",
      body: JSON.stringify({ decision, action }),
    }),
  admitAgentFailureRecovery: (recoveryId: string) =>
    request<AgentFailureRecovery>(
      `/agent/recoveries/${encodeURIComponent(recoveryId)}/admit`,
      { method: "POST" }
    ),
  createAgentExecutionJob: (taskId: string, idempotencyKey: string) =>
    request<{ id: string; state: string }>("/jobs", {
      method: "POST",
      headers: { "Idempotency-Key": idempotencyKey },
      body: JSON.stringify({ task_id: taskId, approval_ids: [] }),
    }),

  // Email
  listEmailDrafts: () => request<EmailDraft[]>("/email/drafts"),
  generateEmail: (payload: {
    purpose: string;
    to_address: string;
    recipient_name: string;
    tone: string;
    category: string;
    language: string;
    context: string;
  }) => request<EmailDraft>("/email/generate", { method: "POST", body: JSON.stringify(payload) }),
  approveEmail: (id: string) =>
    request<{ draft: EmailDraft; note: string }>(`/email/drafts/${id}/approve`, { method: "POST" }),
  deleteEmail: (id: string) => request(`/email/drafts/${id}`, { method: "DELETE" }),

  // Freelance & Income
  listLeads: () => request<FreelanceLead[]>("/freelance/leads"),
  createLead: (payload: {
    client_name: string;
    company: string;
    contact_email: string;
    source: string;
    project_title: string;
    budget_inr: number;
    score: number;
    notes: string;
  }) => request<FreelanceLead>("/freelance/leads", { method: "POST", body: JSON.stringify(payload) }),
  updateLeadStatus: (id: string, status: string) =>
    request<FreelanceLead>(`/freelance/leads/${id}`, {
      method: "PATCH",
      body: JSON.stringify({ status }),
    }),
  deleteLead: (id: string) => request(`/freelance/leads/${id}`, { method: "DELETE" }),
  generateProposal: (payload: {
    lead_id?: string | null;
    client_name: string;
    project_title: string;
    budget_inr: number;
    skills: string;
    notes: string;
  }) =>
    request<{ proposal: string; provider: string; model: string }>("/freelance/proposal", {
      method: "POST",
      body: JSON.stringify(payload),
    }),
  listIncome: () => request<IncomeEntry[]>("/freelance/income"),
  addIncome: (payload: { source: string; description: string; amount_inr: number; status: string }) =>
    request<IncomeEntry>("/freelance/income", { method: "POST", body: JSON.stringify(payload) }),
  deleteIncome: (id: string) => request(`/freelance/income/${id}`, { method: "DELETE" }),

  // Social
  listSocialAccounts: () => request<SocialAccount[]>("/social/accounts"),
  addSocialAccount: (payload: { platform: string; handle: string; display_name: string; notes: string }) =>
    request<SocialAccount>("/social/accounts", { method: "POST", body: JSON.stringify(payload) }),
  deleteSocialAccount: (id: string) => request(`/social/accounts/${id}`, { method: "DELETE" }),
  listSocialPosts: () => request<SocialPost[]>("/social/posts"),
  generateSocialPost: (payload: { platform: string; topic: string; tone: string; language: string }) =>
    request<SocialPost>("/social/generate", { method: "POST", body: JSON.stringify(payload) }),
  updateSocialPostStatus: (id: string, status: string) =>
    request<SocialPost>(`/social/posts/${id}`, {
      method: "PATCH",
      body: JSON.stringify({ status }),
    }),
  deleteSocialPost: (id: string) => request(`/social/posts/${id}`, { method: "DELETE" }),

  // Video Studio
  listVideoProjects: () => request<VideoProject[]>("/video/projects"),
  createVideoProject: (payload: {
    title: string;
    topic: string;
    platform: string;
    duration_seconds: number;
    language: string;
  }) => request<VideoProject>("/video/projects", { method: "POST", body: JSON.stringify(payload) }),
  generateVideoScript: (id: string) =>
    request<VideoProject>(`/video/projects/${id}/script`, { method: "POST" }),
  renderVideo: (id: string) => request<VideoProject>(`/video/projects/${id}/render`, { method: "POST" }),
  deleteVideoProject: (id: string) => request(`/video/projects/${id}`, { method: "DELETE" }),
  videoSrtUrl: (id: string) => `${API_BASE}/video/projects/${id}/srt`,

  // Android Pairing
  listPairedDevices: () => request<PairedDevice[]>("/pairing/devices"),
  pairDevice: (payload: { device_name: string; platform: string; permissions: string }) =>
    request<PairedDevice>("/pairing/devices", { method: "POST", body: JSON.stringify(payload) }),
  revokeDevice: (id: string) => request(`/pairing/devices/${id}`, { method: "DELETE" }),
};
