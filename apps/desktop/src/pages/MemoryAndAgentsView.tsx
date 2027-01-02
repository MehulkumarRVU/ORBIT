import { useCallback, useEffect, useState } from "react";
import {
  CheckCircle2,
  Cpu,
  Lock,
  Pencil,
  Play,
  Plus,
  Search,
  RefreshCw,
  ShieldAlert,
  Star,
  Terminal,
  Trash2,
} from "lucide-react";
import { orbitApi } from "../services/api";
import type {
  AgentTask,
  AgentFailureRecovery,
  AgentRecoveryAction,
  AgentMemoryContext,
  AgentMemoryShareGrant,
  AgentDefinition,
  ApprovalRequest,
  DecompositionPlanExecution,
  MemoryScope,
  MemoryItem,
  MemoryCategory,
  SystemStats,
  ToolExecution,
  ToolSpec,
} from "../types/orbit";

interface PlannedStep {
  id: number;
  title: string;
  tool: string | null;
  arguments: Record<string, unknown>;
  requires_approval: boolean;
  status: string;
}

interface DecompositionTask {
  id: string;
  description: string;
  execution_order: number;
  depends_on: string[];
  expected_output: string;
  assigned_agent: {
    agent_id: string;
    registry_version: number;
    privacy_ceiling: string;
  };
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

function parseDecompositionTasks(serialized: string): DecompositionTask[] {
  try {
    const parsed: unknown = JSON.parse(serialized || "{}");
    if (!isRecord(parsed) || !Array.isArray(parsed.tasks)) return [];
    return parsed.tasks.flatMap((value): DecompositionTask[] => {
      if (!isRecord(value) || !isRecord(value.assigned_agent)) return [];
      const { id, description, execution_order, expected_output } = value;
      const agent = value.assigned_agent;
      if (
        typeof id !== "string" ||
        typeof description !== "string" ||
        typeof execution_order !== "number" ||
        typeof expected_output !== "string" ||
        typeof agent.agent_id !== "string" ||
        typeof agent.registry_version !== "number" ||
        typeof agent.privacy_ceiling !== "string"
      ) {
        return [];
      }
      return [{
        id,
        description,
        execution_order,
        depends_on: Array.isArray(value.depends_on)
          ? value.depends_on.filter((dependency): dependency is string => typeof dependency === "string")
          : [],
        expected_output,
        assigned_agent: {
          agent_id: agent.agent_id,
          registry_version: agent.registry_version,
          privacy_ceiling: agent.privacy_ceiling,
        },
      }];
    });
  } catch {
    return [];
  }
}

function parseAgentSteps(serialized: string): PlannedStep[] {
  try {
    const parsed: unknown = JSON.parse(serialized || "[]");
    if (!Array.isArray(parsed)) return [];
    return parsed.flatMap((value): PlannedStep[] => {
      if (!isRecord(value)) return [];
      return [{
        id: typeof value.id === "number" ? value.id : 0,
        title: typeof value.title === "string" ? value.title : "Step",
        tool: typeof value.tool === "string" ? value.tool : null,
        arguments: isRecord(value.arguments) ? value.arguments : {},
        requires_approval: value.requires_approval === true,
        status: typeof value.status === "string" ? value.status : "pending",
      }];
    });
  } catch {
    return [];
  }
}

function parseApprovalPayload(approval: ApprovalRequest): Record<string, unknown> | null {
  try {
    const payload: unknown = JSON.parse(approval.payload_json);
    return isRecord(payload) ? payload : null;
  } catch {
    return null;
  }
}

function isToolApproval(approval: ApprovalRequest): boolean {
  return approval.resource_summary === `tool:${approval.action_type}` &&
    approval.status === "approved" &&
    approval.consumed_at === null &&
    parseApprovalPayload(approval) !== null;
}

export function MemoryView() {
  const [items, setItems] = useState<MemoryItem[]>([]);
  const [query, setQuery] = useState("");
  const [filterType, setFilterType] = useState("");
  const [content, setContent] = useState("");
  const [memoryType, setMemoryType] = useState<MemoryCategory>("fact");
  const [memoryScope, setMemoryScope] = useState<MemoryScope>("user");
  const [selectedAgentId, setSelectedAgentId] = useState("");
  const [sourceTaskId, setSourceTaskId] = useState("");
  const [agentDefinitions, setAgentDefinitions] = useState<AgentDefinition[]>([]);
  const [shareGrants, setShareGrants] = useState<AgentMemoryShareGrant[]>([]);
  const [shareRecipients, setShareRecipients] = useState<Record<string, string>>({});
  const [shareExpiryDays, setShareExpiryDays] = useState<Record<string, number>>({});
  const [memoryError, setMemoryError] = useState<string | null>(null);
  const [sourceTasks, setSourceTasks] = useState<AgentTask[]>([]);
  const [tags, setTags] = useState("");
  const [importance, setImportance] = useState(4);
  const [editingId, setEditingId] = useState<string | null>(null);
  const [editContent, setEditContent] = useState("");

  const load = useCallback(async () => {
    try {
      const [data, definitions, tasks, shares] = await Promise.all([
        orbitApi.listMemories(query, filterType),
        orbitApi.listAgents(),
        orbitApi.listAgentTasks(),
        orbitApi.listAgentMemoryShares(),
      ]);
      setItems(data);
      setAgentDefinitions(definitions);
      setSourceTasks(tasks);
      setShareGrants(shares);
      setMemoryError(null);
    } catch (error) {
      setMemoryError(error instanceof Error ? error.message : "Memory and sharing state could not be loaded.");
      throw error;
    }
  }, [query, filterType]);

  useEffect(() => {
    load().catch(() => {});
  }, [load]);

  const handleAdd = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!content.trim()) return;
    await orbitApi.createMemory({
      memory_type: memoryType,
      memory_scope: memoryScope,
      agent_id: memoryScope === "agent" ? selectedAgentId || null : null,
      source_task_id: memoryScope === "task" ? sourceTaskId || null : null,
      content,
      tags,
      importance,
      is_private: true,
    });
    setContent("");
    setTags("");
    load();
  };

  const handleUpdate = async (item: MemoryItem) => {
    if (!editContent.trim()) return;
    await orbitApi.updateMemory(item.id, { content: editContent });
    setEditingId(null);
    setEditContent("");
    await load();
  };

  const handleShare = async (item: MemoryItem) => {
    const recipientId = shareRecipients[item.id];
    const recipient = agentDefinitions.find((agent) => agent.agent_id === recipientId);
    if (!recipient || !item.agent_id) {
      setMemoryError("Select an enabled recipient agent before authorizing a share.");
      return;
    }
    if (!window.confirm(
      `Authorize ${recipient.display_name} to use this agent-specific memory as planning context until it expires?`
    )) {
      return;
    }
    try {
      const expiresAt = new Date(
        Date.now() + (shareExpiryDays[item.id] ?? 30) * 24 * 60 * 60 * 1000
      ).toISOString();
      await orbitApi.createAgentMemoryShare({
        memory_id: item.id,
        recipient_agent_id: recipientId,
        permitted_scope: "planning_context",
        expires_at: expiresAt,
      });
      await load();
    } catch (error) {
      setMemoryError(error instanceof Error ? error.message : "The memory share could not be authorized.");
    }
  };

  const handleRevokeShare = async (grant: AgentMemoryShareGrant) => {
    if (!window.confirm("Revoke this agent's access to the shared planning context?")) return;
    try {
      await orbitApi.revokeAgentMemoryShare(grant.id);
      await load();
    } catch (error) {
      setMemoryError(error instanceof Error ? error.message : "The memory share could not be revoked.");
    }
  };

  return (
    <div className="h-full flex flex-col gap-4 overflow-y-auto pr-1">
      <div className="hud-panel rounded-2xl p-5">
        <div className="flex items-center justify-between mb-4">
          <div>
            <h2 className="text-lg font-semibold text-slate-100">Persistent Memory Vault</h2>
            <p className="text-xs text-slate-400">
              Owner-controlled SQLite knowledge. Agent-specific sharing is explicit, recipient-bound, and planning-only.
            </p>
          </div>
          <span className="flex items-center gap-1.5 text-[11px] font-mono text-emerald-300 bg-emerald-500/10 border border-emerald-400/30 rounded-full px-3 py-1">
            <Lock className="w-3 h-3" /> LOCAL SQLITE
          </span>
        </div>

        <form onSubmit={handleAdd} className="grid grid-cols-1 md:grid-cols-12 gap-2.5">
          <select
            value={memoryType}
            onChange={(e) => setMemoryType(e.target.value as MemoryCategory)}
            className="md:col-span-2 hud-card rounded-xl px-3 py-2.5 text-xs text-slate-200 outline-none"
          >
            <option value="fact">Fact</option>
            <option value="preference">Preference</option>
            <option value="project">Project</option>
            <option value="contact">Contact</option>
            <option value="goal">Goal</option>
            <option value="rule">Rule</option>
            <option value="note">Note</option>
          </select>
          <select
            value={memoryScope}
            onChange={(e) => setMemoryScope(e.target.value as MemoryScope)}
            className="md:col-span-2 hud-card rounded-xl px-3 py-2.5 text-xs text-slate-200 outline-none"
            aria-label="Memory scope"
          >
            <option value="user">User context</option>
            <option value="project">Project context</option>
            <option value="task">Task history</option>
            <option value="agent">Agent-specific</option>
          </select>
          {memoryScope === "agent" && (
            <select
              value={selectedAgentId}
              onChange={(e) => setSelectedAgentId(e.target.value)}
              className="md:col-span-2 hud-card rounded-xl px-3 py-2.5 text-xs text-slate-200 outline-none"
              aria-label="Memory agent"
              required
            >
              <option value="">Select agent</option>
              {agentDefinitions.map((agent) => (
                <option key={agent.agent_id} value={agent.agent_id}>{agent.display_name}</option>
              ))}
            </select>
          )}
          {memoryScope === "task" && (
            <select
              value={sourceTaskId}
              onChange={(e) => setSourceTaskId(e.target.value)}
              className="md:col-span-2 hud-card rounded-xl px-3 py-2.5 text-xs text-slate-200 outline-none"
              aria-label="Source task"
              required
            >
              <option value="">Select source task</option>
              {sourceTasks.map((task) => (
                <option key={task.id} value={task.id}>{task.objective.slice(0, 60)}</option>
              ))}
            </select>
          )}
          <input
            value={content}
            onChange={(e) => setContent(e.target.value)}
            placeholder="Remember something important for next time..."
            className="md:col-span-5 hud-card rounded-xl px-3.5 py-2.5 text-sm text-slate-100 outline-none focus:border-cyan-400/50"
          />
          <input
            value={tags}
            onChange={(e) => setTags(e.target.value)}
            placeholder="Tags (comma-separated)"
            className="md:col-span-2 hud-card rounded-xl px-3 py-2.5 text-xs text-slate-200 outline-none"
          />
          <select
            value={importance}
            onChange={(e) => setImportance(Number(e.target.value))}
            className="md:col-span-1 hud-card rounded-xl px-2 py-2.5 text-xs text-amber-300 outline-none"
          >
            {[5, 4, 3, 2, 1].map((n) => (
              <option key={n} value={n}>
                ★ {n}
              </option>
            ))}
          </select>
          <button
            type="submit"
            className="md:col-span-2 bg-cyan-500/20 hover:bg-cyan-500/30 border border-cyan-400/40 text-cyan-100 rounded-xl px-3 py-2.5 text-xs font-medium flex items-center justify-center gap-1.5"
          >
            <Plus className="w-3.5 h-3.5" /> Save Memory
          </button>
        </form>
      </div>
      {memoryError && (
        <p role="alert" className="rounded-xl border border-rose-400/30 bg-rose-500/10 px-3 py-2 text-xs text-rose-200">
          {memoryError}
        </p>
      )}

      <div className="flex items-center gap-2.5">
        <div className="relative flex-1">
          <Search className="w-4 h-4 text-slate-500 absolute left-3 top-2.5" />
          <input
            value={query}
            onChange={(e) => setQuery(e.target.value)}
            placeholder="Search memories..."
            className="w-full hud-card rounded-xl pl-9 pr-3 py-2 text-sm text-slate-100 outline-none focus:border-cyan-400/50"
          />
        </div>
        <select
          value={filterType}
          onChange={(e) => setFilterType(e.target.value)}
          className="hud-card rounded-xl px-3 py-2 text-xs text-slate-200 outline-none"
        >
          <option value="">All types</option>
          <option value="fact">Fact</option>
          <option value="preference">Preference</option>
          <option value="project">Project</option>
          <option value="contact">Contact</option>
          <option value="goal">Goal</option>
          <option value="rule">Rule</option>
          <option value="note">Note</option>
        </select>
      </div>

      <div className="grid grid-cols-1 md:grid-cols-2 gap-3">
        {items.map((item) => (
          <div key={item.id} className="hud-panel rounded-2xl p-4 flex flex-col justify-between gap-3">
            <div>
              <div className="flex items-center justify-between gap-2 mb-2">
                <span className="text-[10px] font-mono uppercase px-2 py-0.5 rounded-full bg-cyan-500/15 text-cyan-300 border border-cyan-400/25">
                  {item.memory_type} · {item.memory_scope}
                </span>
                <div className="flex items-center gap-2">
                  <span className="flex items-center gap-0.5 text-[11px] text-amber-300">
                    <Star className="w-3 h-3 fill-amber-300" /> {item.importance}
                  </span>
                  <button
                    onClick={() => orbitApi.revokeMemory(item.id).then(load)}
                    disabled={Boolean(item.revoked_at)}
                    className="text-slate-500 hover:text-amber-300 transition disabled:opacity-40"
                    title="Revoke memory from future retrieval"
                  >
                    <Lock className="w-3.5 h-3.5" />
                  </button>
                  <button
                    disabled={Boolean(item.revoked_at)}
                    onClick={() => {
                      setEditingId(item.id);
                      setEditContent(item.content);
                    }}
                    className="text-slate-500 hover:text-cyan-300 transition disabled:opacity-40"
                    title="Correct memory"
                  >
                    <Pencil className="w-3.5 h-3.5" />
                  </button>
                  <button
                    onClick={() => orbitApi.deleteMemory(item.id).then(load)}
                    className="text-slate-500 hover:text-rose-400 transition"
                  >
                    <Trash2 className="w-3.5 h-3.5" />
                  </button>
                </div>
              </div>
              {editingId === item.id ? (
                <div className="space-y-2">
                  <textarea
                    value={editContent}
                    onChange={(event) => setEditContent(event.target.value)}
                    className="w-full min-h-20 hud-card rounded-xl px-3 py-2 text-sm text-slate-100 outline-none focus:border-cyan-400/50"
                    aria-label="Correct memory content"
                  />
                  <div className="flex gap-2">
                    <button type="button" onClick={() => handleUpdate(item)} className="rounded-lg px-2.5 py-1 text-xs bg-cyan-500/20 text-cyan-100">Save correction</button>
                    <button type="button" onClick={() => setEditingId(null)} className="rounded-lg px-2.5 py-1 text-xs bg-white/5 text-slate-300">Cancel</button>
                  </div>
                </div>
              ) : (
                <p className="text-sm text-slate-100 leading-relaxed">{item.content}</p>
              )}
              <p className="mt-2 text-[10px] text-slate-500">
                Updated {new Date(item.updated_at).toLocaleString()}
                {item.source_message_id ? " · explicit chat request" : " · saved by owner"}
                {item.agent_id ? ` · agent ${item.agent_id}` : ""}
                {item.source_task_id ? ` · task ${item.source_task_id}` : ""}
                {item.expires_at ? ` · expires ${new Date(item.expires_at).toLocaleDateString()}` : ""}
                {item.revoked_at ? " · revoked" : ""}
              </p>
            </div>
            {item.tags && (
              <p className="text-[11px] font-mono text-slate-400">#{item.tags.replaceAll(",", " #")}</p>
            )}
            {item.memory_scope === "agent" && item.agent_id && (
              <div className="rounded-xl border border-violet-400/20 bg-violet-500/5 p-3 space-y-2">
                <p className="text-[10px] uppercase tracking-wide text-violet-200">
                  Explicit cross-agent sharing · planning context only · no tool authority
                </p>
                <div className="flex flex-wrap gap-2">
                  <select
                    value={shareRecipients[item.id] ?? ""}
                    onChange={(event) => setShareRecipients((current) => ({
                      ...current,
                      [item.id]: event.target.value,
                    }))}
                    aria-label={`Recipient agent for ${item.id}`}
                    className="min-w-36 flex-1 hud-card rounded-lg px-2 py-1.5 text-xs text-slate-200 outline-none"
                  >
                    <option value="">Select recipient</option>
                    {agentDefinitions
                      .filter((agent) => agent.agent_id !== item.agent_id && agent.memory_access === "owner_memory")
                      .map((agent) => (
                        <option key={agent.agent_id} value={agent.agent_id}>{agent.display_name}</option>
                      ))}
                  </select>
                  <select
                    value={shareExpiryDays[item.id] ?? 30}
                    onChange={(event) => setShareExpiryDays((current) => ({
                      ...current,
                      [item.id]: Number(event.target.value),
                    }))}
                    aria-label={`Share expiration for ${item.id}`}
                    className="hud-card rounded-lg px-2 py-1.5 text-xs text-slate-200 outline-none"
                  >
                    {[1, 7, 30, 90].map((days) => (
                      <option key={days} value={days}>{days} days</option>
                    ))}
                  </select>
                  <button
                    type="button"
                    onClick={() => handleShare(item)}
                    disabled={
                      Boolean(item.revoked_at) ||
                      Boolean(item.expires_at && Date.parse(item.expires_at) <= Date.now()) ||
                      !shareRecipients[item.id] ||
                      shareGrants.some((grant) =>
                        grant.memory_id === item.id &&
                        grant.recipient_agent_id === shareRecipients[item.id] &&
                        grant.status === "active"
                      )
                    }
                    className="rounded-lg border border-violet-300/30 bg-violet-500/15 px-3 py-1.5 text-xs text-violet-100 disabled:opacity-40"
                  >
                    Authorize share
                  </button>
                </div>
                {shareGrants
                  .filter((grant) => grant.memory_id === item.id)
                  .map((grant) => (
                    <div key={grant.id} className="flex items-center justify-between gap-2 text-[10px] text-slate-300">
                      <span>
                        {grant.source_agent_id} → {grant.recipient_agent_id} · {grant.status} · expires{" "}
                        {new Date(grant.expires_at).toLocaleDateString()}
                      </span>
                      {grant.status !== "revoked" && (
                        <button
                          type="button"
                          onClick={() => handleRevokeShare(grant)}
                          className="text-rose-300 hover:text-rose-200"
                          aria-label={`Revoke share ${grant.id}`}
                        >
                          Revoke
                        </button>
                      )}
                    </div>
                  ))}
              </div>
            )}
          </div>
        ))}
        {items.length === 0 && (
          <div className="hud-card rounded-2xl p-8 text-center text-sm text-slate-400 md:col-span-2">
            No memories stored yet. Add your preferences, active projects, or rules above.
          </div>
        )}
      </div>
    </div>
  );
}

export function AgentsView() {
  const [stats, setStats] = useState<SystemStats | null>(null);
  const [tools, setTools] = useState<ToolSpec[]>([]);
  const [history, setHistory] = useState<ToolExecution[]>([]);
  const [tasks, setTasks] = useState<AgentTask[]>([]);
  const [memoryContexts, setMemoryContexts] = useState<Record<string, AgentMemoryContext[]>>({});
  const [planExecutionStatuses, setPlanExecutionStatuses] = useState<
    Record<string, DecompositionPlanExecution | null>
  >({});
  const [failureRecoveries, setFailureRecoveries] = useState<Record<string, AgentFailureRecovery[]>>({});
  const [approvals, setApprovals] = useState<ApprovalRequest[]>([]);
  const [agentApprovalIds, setAgentApprovalIds] = useState<Record<string, string[]>>({});
  const [replanReasons, setReplanReasons] = useState<Record<string, string>>({});
  const [approvalNotice, setApprovalNotice] = useState("");
  const [objective, setObjective] = useState("");
  const [appChoice, setAppChoice] = useState("notepad");
  const [busy, setBusy] = useState(false);

  const loadAll = useCallback(async () => {
    const [st, tl, hist, tk, approvalRequests] = await Promise.all([
      orbitApi.systemStats(),
      orbitApi.listTools(),
      orbitApi.toolHistory(),
      orbitApi.listAgentTasks(),
      orbitApi.listApprovals(),
    ]);
    setStats(st);
    setTools(tl);
    setHistory(hist);
    setTasks(tk);
    setApprovals(approvalRequests);
    const contexts: Record<string, AgentMemoryContext[]> = {};
    await Promise.all(tk.filter((task) => (
      typeof task.memory_context_json === "string" && task.memory_context_json !== "[]"
    )).map(async (task) => {
      try {
        contexts[task.id] = await orbitApi.getAgentTaskMemoryContext(task.id);
      } catch {
        contexts[task.id] = [];
      }
    }));
    setMemoryContexts(contexts);
    const statuses: Record<string, DecompositionPlanExecution | null> = {};
    await Promise.all(tk.filter((task) => task.decomposition_status !== "not_required").map(async (task) => {
      try {
        statuses[task.id] = await orbitApi.getAgentPlanExecutionStatus(task.id);
      } catch {
        statuses[task.id] = null;
      }
    }));
    setPlanExecutionStatuses(statuses);
    const recoveries: Record<string, AgentFailureRecovery[]> = {};
    await Promise.all(tk.filter((task) => ["failed", "cancelled"].includes(task.status)).map(async (task) => {
      try {
        recoveries[task.id] = await orbitApi.getAgentFailureRecoveries(task.id);
      } catch {
        recoveries[task.id] = [];
      }
    }));
    setFailureRecoveries(recoveries);
  }, []);

  useEffect(() => {
    loadAll().catch(() => {});
  }, [loadAll]);

  const activePlanIds = tasks
    .filter((task) => {
      if (task.decomposition_status !== "approved") return false;
      const status = planExecutionStatuses[task.id]?.orchestration_status;
      return status
        ? ["admitting", "queued", "running"].includes(status)
        : ["planned", "running", "waiting_children"].includes(task.status);
    })
    .map((task) => task.id)
    .join(",");

  useEffect(() => {
    if (!activePlanIds) return;
    const taskIds = activePlanIds.split(",");
    const refresh = async () => {
      const statuses: Record<string, DecompositionPlanExecution | null> = {};
      await Promise.all(taskIds.map(async (taskId) => {
        try {
          statuses[taskId] = await orbitApi.getAgentPlanExecutionStatus(taskId);
        } catch {
          statuses[taskId] = null;
        }
      }));
      setPlanExecutionStatuses((current) => ({ ...current, ...statuses }));
    };
    const timer = window.setInterval(() => {
      void refresh();
    }, 2500);
    return () => window.clearInterval(timer);
  }, [activePlanIds]);

  const handlePlan = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!objective.trim()) return;
    setBusy(true);
    try {
      await orbitApi.createAgentPlan(objective);
      setObjective("");
      await loadAll();
    } catch (caught) {
      setApprovalNotice(caught instanceof Error ? caught.message : "Unable to create the agent plan.");
    } finally {
      setBusy(false);
    }
  };

  const requestApproval = async (actionType: string, args: Record<string, unknown>) => {
    const request = await orbitApi.createApprovalRequest({
      action_type: actionType,
      resource_summary: `tool:${actionType}`,
      payload: args,
    });
    setApprovalNotice(`Approval request created: ${request.id}`);
    await loadAll();
  };

  const handleQuickTool = async (name: string, args: Record<string, unknown> = {}) => {
    const spec = tools.find((tool) => tool.name === name);
    if (spec?.requires_approval) {
      await requestApproval(name, args);
      return;
    }
    await orbitApi.executeTool(name, args);
    await loadAll();
  };

  const requestAgentApprovals = async (task: AgentTask, steps: PlannedStep[]) => {
    const sensitiveSteps = steps.filter((step) => step.requires_approval && step.tool);
    if (sensitiveSteps.length === 0) return;
    setBusy(true);
    setApprovalNotice("");
    const ids: string[] = [];
    try {
      for (const step of sensitiveSteps) {
        const actionType = step.tool;
        if (!actionType) continue;
        const request = await orbitApi.createApprovalRequest({
          action_type: actionType,
          resource_summary: `tool:${actionType}`,
          payload: step.arguments,
          agent_task_id: task.id,
          agent_step_id: step.id,
        });
        ids.push(request.id);
      }
      setAgentApprovalIds((current) => ({ ...current, [task.id]: ids }));
      setApprovalNotice(`Created ${ids.length} exact approval request(s) for task ${task.id}.`);
      await loadAll();
    } catch (caught) {
      if (ids.length > 0) {
        setAgentApprovalIds((current) => ({ ...current, [task.id]: ids }));
        setApprovalNotice(`Created ${ids.length} of ${sensitiveSteps.length} request(s); the remaining request failed.`);
      } else {
        setApprovalNotice(caught instanceof Error ? caught.message : "Unable to create approval requests.");
      }
    } finally {
      setBusy(false);
    }
  };

  const executeApprovedTool = async (approval: ApprovalRequest) => {
    const payload = parseApprovalPayload(approval);
    if (!payload || !isToolApproval(approval)) {
      setApprovalNotice("This approval is no longer available for an exact tool execution.");
      return;
    }
    setBusy(true);
    setApprovalNotice("");
    try {
      await orbitApi.executeTool(approval.action_type, payload, approval.id);
      setApprovalNotice(`Executed the approved action using request ${approval.id}.`);
      await loadAll();
    } catch (caught) {
      setApprovalNotice(caught instanceof Error ? caught.message : "The approved action could not be executed.");
    } finally {
      setBusy(false);
    }
  };

  const decidePlan = async (task: AgentTask, decision: "approve" | "reject" | "revoke") => {
    setBusy(true);
    setApprovalNotice("");
    try {
      await orbitApi.decideDecompositionPlan(task.id, task.decomposition_fingerprint, decision);
      setApprovalNotice(`Plan ${decision === "approve" ? "approved" : decision === "reject" ? "rejected" : "revoked"}.`);
      await loadAll();
    } catch (caught) {
      setApprovalNotice(caught instanceof Error ? caught.message : "The plan decision could not be saved.");
    } finally {
      setBusy(false);
    }
  };

  const admitPlan = async (task: AgentTask) => {
    setBusy(true);
    setApprovalNotice("");
    try {
      const idempotencyKey = `orbit-plan-${task.id}-${task.decomposition_fingerprint.slice(0, 16)}`;
      const job = await orbitApi.createAgentExecutionJob(task.id, idempotencyKey);
      setApprovalNotice(`Plan admitted to the sequential worker queue (${job.id}).`);
      await loadAll();
    } catch (caught) {
      setApprovalNotice(caught instanceof Error ? caught.message : "The approved plan could not be admitted.");
    } finally {
      setBusy(false);
    }
  };

  const proposeRevision = async (task: AgentTask) => {
    const reason = (replanReasons[task.id] ?? "").trim();
    if (!reason) return;
    setBusy(true);
    setApprovalNotice("");
    try {
      const reasonKey = encodeURIComponent(reason).replace(/%/g, "_").slice(0, 24) || "revision";
      const requestKey = `replan-${task.id}-${task.decomposition_fingerprint.slice(0, 12)}-${reasonKey}`;
      await orbitApi.proposeAgentPlanRevision(
        task.id,
        task.decomposition_fingerprint,
        requestKey,
        reason
      );
      setReplanReasons((current) => ({ ...current, [task.id]: "" }));
      setApprovalNotice("A revised plan proposal was created. Review and approve it separately before admission.");
      await loadAll();
    } catch (caught) {
      setApprovalNotice(caught instanceof Error ? caught.message : "The revised plan could not be proposed.");
    } finally {
      setBusy(false);
    }
  };

  const assessFailure = async (task: AgentTask) => {
    setBusy(true);
    setApprovalNotice("");
    try {
      await orbitApi.assessAgentFailure(task.id);
      setApprovalNotice("Failure evidence recorded. Review the recovery options; no work has been admitted.");
      await loadAll();
    } catch (caught) {
      setApprovalNotice(caught instanceof Error ? caught.message : "Failure analysis could not be recorded.");
    } finally {
      setBusy(false);
    }
  };

  const decideRecovery = async (
    recovery: AgentFailureRecovery,
    decision: "approve" | "reject",
    action: AgentRecoveryAction
  ) => {
    setBusy(true);
    setApprovalNotice("");
    try {
      await orbitApi.decideAgentFailureRecovery(recovery.id, decision, action);
      setApprovalNotice(
        decision === "approve"
          ? `Recovery action "${action}" approved. Admit it separately to create a revised plan proposal.`
          : "Recovery proposal rejected."
      );
      await loadAll();
    } catch (caught) {
      setApprovalNotice(caught instanceof Error ? caught.message : "Recovery decision could not be saved.");
    } finally {
      setBusy(false);
    }
  };

  const admitRecovery = async (recovery: AgentFailureRecovery) => {
    setBusy(true);
    setApprovalNotice("");
    try {
      await orbitApi.admitAgentFailureRecovery(recovery.id);
      setApprovalNotice("Recovery admitted as a revised plan proposal. Review and approve that plan separately.");
      await loadAll();
    } catch (caught) {
      setApprovalNotice(caught instanceof Error ? caught.message : "Recovery admission was blocked.");
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className="h-full flex flex-col gap-4 overflow-y-auto pr-1">
      {/* Live Telemetry Row */}
      <div className="grid grid-cols-2 lg:grid-cols-4 gap-3">
        {[
          { label: "CPU LOAD", value: stats ? `${stats.cpu_percent}%` : "--", sub: stats ? `${stats.cpu_cores} logical cores` : "" },
          { label: "MEMORY", value: stats ? `${stats.ram_used_gb} / ${stats.ram_total_gb} GB` : "--", sub: stats ? `${stats.ram_percent}% used` : "" },
          { label: "DISK FREE", value: stats ? `${stats.disk_free_gb} GB` : "--", sub: stats ? `${stats.disk_percent}% used` : "" },
          { label: "PLATFORM", value: stats?.os ?? "Windows", sub: "Allowlist Guard Active" },
        ].map((card) => (
          <div key={card.label} className="hud-panel rounded-2xl p-4">
            <p className="text-[10px] font-mono tracking-[0.18em] text-cyan-300/80">{card.label}</p>
            <p className="text-xl font-semibold text-slate-100 mt-1">{card.value}</p>
            <p className="text-[11px] text-slate-400 mt-0.5">{card.sub}</p>
          </div>
        ))}
      </div>

      {/* Agent Planner */}
      <div className="hud-panel rounded-2xl p-5 space-y-4">
        <div className="flex items-center gap-2">
          <Cpu className="w-5 h-5 text-cyan-300" />
          <div>
            <h2 className="text-base font-semibold text-slate-100">Autonomous Agent Planner</h2>
            <p className="text-xs text-slate-400">
              Use relevant authorized memory as context, then create bounded plans with explicit approval gates.
            </p>
          </div>
        </div>

        <form onSubmit={handlePlan} className="flex gap-2.5">
          <input
            value={objective}
            onChange={(e) => setObjective(e.target.value)}
            placeholder='e.g. "Check system health and analyze my project workspace"'
            className="flex-1 hud-card rounded-xl px-4 py-2.5 text-sm text-slate-100 outline-none focus:border-cyan-400/50"
          />
          <button
            type="submit"
            disabled={busy}
            className="px-4 py-2.5 rounded-xl bg-cyan-500/20 hover:bg-cyan-500/30 border border-cyan-400/40 text-cyan-100 text-sm font-medium"
          >
            {busy ? "Planning..." : "Create Plan"}
          </button>
        </form>

        <div className="space-y-2.5">
          {tasks.map((task) => {
            const steps = parseAgentSteps(task.steps_json);
            const decompositionTasks = parseDecompositionTasks(task.decomposition_json);
            const taskMemoryContexts = memoryContexts[task.id] ?? [];
            const sensitiveSteps = steps.filter((step) => step.requires_approval && step.tool);
            const approvalIds = agentApprovalIds[task.id] ?? [];
            const planExecution = planExecutionStatuses[task.id];
            const planTaskStatuses = new Map(
              (planExecution?.tasks ?? []).map((item) => [item.plan_task_id, item] as const)
            );
            const currentPlanTask = decompositionTasks.find(
              (item) => item.id === planExecution?.current_subtask_id
            );
            const allApprovalsApproved =
              sensitiveSteps.length > 0 &&
              approvalIds.length === sensitiveSteps.length &&
              approvalIds.every((id) => approvals.some((approval) => approval.id === id && approval.status === "approved"));
            return (
              <div key={task.id} className="hud-card rounded-xl p-4 space-y-2.5">
                <div className="flex items-center justify-between gap-2">
                  <div>
                    <p className="text-sm font-medium text-slate-100">{task.objective}</p>
                    <p className="text-[11px] font-mono text-slate-400">
                      STATUS: {task.status.toUpperCase()} {task.result_summary ? `· ${task.result_summary}` : ""}
                    </p>
                  </div>
                  {task.decomposition_status !== "not_required" ? (
                    <span className="rounded-lg border border-cyan-400/30 px-2.5 py-1 text-[10px] font-mono uppercase text-cyan-200">
                      PLAN {task.decomposition_status}
                    </span>
                  ) : (
                    <div className="flex items-center gap-2">
                    {task.requires_approval ? (
                      <>
                      <button
                        onClick={() => void requestAgentApprovals(task, steps)}
                        disabled={busy || sensitiveSteps.length === 0}
                        className="px-3 py-1.5 rounded-lg bg-amber-500/20 border border-amber-400/40 text-amber-200 text-xs flex items-center gap-1 disabled:opacity-50"
                      >
                        <ShieldAlert className="w-3.5 h-3.5" /> Request exact approvals
                      </button>
                      <button
                        onClick={async () => {
                          setBusy(true);
                          try {
                            await orbitApi.executeAgentTask(task.id, approvalIds);
                            await loadAll();
                          } catch (caught) {
                            setApprovalNotice(caught instanceof Error ? caught.message : "Agent execution failed.");
                          } finally {
                            setBusy(false);
                          }
                        }}
                        disabled={busy || !allApprovalsApproved}
                        className="px-3 py-1.5 rounded-lg bg-emerald-500/20 border border-emerald-400/40 text-emerald-200 text-xs flex items-center gap-1 disabled:opacity-50"
                      >
                        <Play className="w-3.5 h-3.5" /> Run with approved IDs
                      </button>
                      </>
                    ) : (
                      <button
                        onClick={async () => {
                          setBusy(true);
                          try {
                            await orbitApi.executeAgentTask(task.id);
                            await loadAll();
                          } catch (caught) {
                            setApprovalNotice(caught instanceof Error ? caught.message : "Agent execution failed.");
                          } finally {
                            setBusy(false);
                          }
                        }}
                        disabled={busy}
                        className="px-3 py-1.5 rounded-lg bg-emerald-500/20 border border-emerald-400/40 text-emerald-200 text-xs flex items-center gap-1 disabled:opacity-50"
                      >
                        <Play className="w-3.5 h-3.5" /> Run
                      </button>
                    )}
                    </div>
                  )}
                </div>
                {task.decomposition_status !== "not_required" ? (
                  <div className="space-y-3">
                    <ol className="space-y-2">
                      {decompositionTasks.map((item) => (
                        <li key={item.id} className="rounded-lg bg-black/25 px-3 py-2 text-xs text-slate-300">
                          <p className="font-medium text-slate-100">
                            {item.execution_order}. {item.description}
                          </p>
                          <p className="mt-1 text-[11px] text-slate-400">
                            {item.assigned_agent.agent_id} v{item.assigned_agent.registry_version}
                            {" · "}{item.assigned_agent.privacy_ceiling}
                            {item.depends_on.length > 0 ? ` · depends on ${item.depends_on.join(", ")}` : ""}
                          </p>
                          {task.decomposition_status === "approved" && (
                            <p className="mt-1 text-[11px] font-mono text-cyan-200/80">
                              STATUS: {planTaskStatuses.get(item.id)?.status ?? "pending"}
                            </p>
                          )}
                          {planTaskStatuses.get(item.id)?.safe_failure_explanation && (
                            <p className="mt-1 text-[11px] text-rose-200">
                              {planTaskStatuses.get(item.id)?.safe_failure_explanation}
                            </p>
                          )}
                          <p className="mt-1 text-[11px] text-slate-400">Expected: {item.expected_output}</p>
                        </li>
                      ))}
                    </ol>
                    <div className="flex flex-wrap gap-2">
                      {task.decomposition_status === "proposed" && (
                        <>
                          <button
                            type="button"
                            onClick={() => void decidePlan(task, "approve")}
                            disabled={busy || decompositionTasks.length === 0}
                            className="rounded-lg border border-emerald-400/40 bg-emerald-500/20 px-3 py-1.5 text-xs text-emerald-200 disabled:opacity-50"
                          >
                            Approve plan
                          </button>
                          <button
                            type="button"
                            onClick={() => void decidePlan(task, "reject")}
                            disabled={busy}
                            className="rounded-lg border border-rose-400/40 bg-rose-500/10 px-3 py-1.5 text-xs text-rose-200 disabled:opacity-50"
                          >
                            Reject plan
                          </button>
                        </>
                      )}
                      {task.decomposition_status === "approved" && task.status === "planned" && (
                        <>
                          <button
                            type="button"
                            onClick={() => void admitPlan(task)}
                            disabled={busy}
                            className="rounded-lg border border-cyan-400/40 bg-cyan-500/20 px-3 py-1.5 text-xs text-cyan-100 disabled:opacity-50"
                          >
                            Admit plan
                          </button>
                          <button
                            type="button"
                            onClick={() => void decidePlan(task, "revoke")}
                            disabled={busy}
                            className="rounded-lg border border-rose-400/40 bg-rose-500/10 px-3 py-1.5 text-xs text-rose-200 disabled:opacity-50"
                          >
                            Revoke approval
                          </button>
                        </>
                      )}
                    </div>
                    {task.decomposition_status === "approved" && (
                      <div className="rounded-lg border border-cyan-400/15 bg-black/20 px-3 py-2 text-[11px] text-slate-300">
                        <p>
                          APPROVAL: {planExecution?.approval_status ?? "approved"}
                          {" · ORCHESTRATION: "}
                          {planExecution?.orchestration_status.toUpperCase() ?? "STATUS UNAVAILABLE"}
                        </p>
                        {currentPlanTask && (
                          <p className="mt-1">
                            CURRENT SUBTASK: {currentPlanTask.execution_order}. {currentPlanTask.description}
                          </p>
                        )}
                        {planExecution?.revision_number != null && (
                          <div className="mt-1">
                            <p>
                              REVISION {planExecution.revision_number}
                              {planExecution.parent_task_id ? ` · SOURCE ${planExecution.parent_task_id}` : ""}
                            </p>
                            {planExecution.replan_reason && <p>REASON: {planExecution.replan_reason}</p>}
                            {planExecution.change_summary && (
                              <div>
                                <p>
                                  CHANGES: +{planExecution.change_summary.added.length}
                                  {" · "}{planExecution.change_summary.removed.length} removed
                                  {" · "}{planExecution.change_summary.modified.length} modified
                                  {" · "}{planExecution.change_summary.retained.length} retained
                                </p>
                                <ul className="mt-1 space-y-0.5">
                                  {planExecution.change_summary.added.map((change) => (
                                    <li key={`added-${change.proposal_id}`}>ADDED: {change.description}</li>
                                  ))}
                                  {planExecution.change_summary.removed.map((change) => (
                                    <li key={`removed-${change.task_id}`}>REMOVED: {change.description}</li>
                                  ))}
                                  {planExecution.change_summary.modified.map((change) => (
                                    <li key={`modified-${change.task_id}`}>
                                      MODIFIED: {change.previous} -&gt; {change.proposed}
                                    </li>
                                  ))}
                                  {planExecution.change_summary.retained.map((change) => (
                                    <li key={`retained-${change.task_id}`}>RETAINED: {change.description}</li>
                                  ))}
                                </ul>
                              </div>
                            )}
                          </div>
                        )}
                        {planExecution?.safe_failure_explanation && (
                          <p className="mt-1 text-rose-200">{planExecution.safe_failure_explanation}</p>
                        )}
                        {!planExecution && (
                          <p className="mt-1 text-amber-200">Execution status is unavailable; refresh to retry.</p>
                        )}
                      </div>
                    )}
                    {task.decomposition_status === "approved"
                      && ["failed", "cancelled", "blocked"].includes(
                        planExecution?.orchestration_status ?? ""
                      ) && (
                        <div className="flex flex-wrap gap-2">
                          <input
                            value={replanReasons[task.id] ?? ""}
                            onChange={(event) => setReplanReasons((current) => ({
                              ...current,
                              [task.id]: event.target.value,
                            }))}
                            maxLength={500}
                            placeholder="Why is a revised plan needed?"
                            className="min-w-[220px] flex-1 rounded-lg border border-amber-400/20 bg-black/25 px-3 py-1.5 text-xs text-slate-100"
                            aria-label="Reason for revised plan"
                          />
                          <button
                            type="button"
                            onClick={() => void proposeRevision(task)}
                            disabled={busy || !(replanReasons[task.id] ?? "").trim()}
                            className="rounded-lg border border-amber-400/40 bg-amber-500/15 px-3 py-1.5 text-xs text-amber-100 disabled:opacity-50"
                          >
                            Propose revision
                          </button>
                        </div>
                      )}
                    <p className="text-[11px] text-slate-400">
                      {task.status === "waiting_children"
                        ? "Plan admitted. Child tasks execute sequentially under the existing authorization checks."
                        : "Approval does not queue or run work. Admission is a separate action and child tasks execute sequentially."}
                    </p>
                  </div>
                ) : (
                  <>
                    {task.requires_approval && (
                      <p className="text-[11px] text-amber-200/80">
                        Exact request IDs: {approvalIds.length > 0 ? approvalIds.join(", ") : "not created"}
                        {sensitiveSteps.length > 0 && ` · ${approvalIds.length}/${sensitiveSteps.length} request(s)`}
                      </p>
                    )}
                    <div className="grid grid-cols-1 md:grid-cols-2 gap-1.5">
                      {steps.map((s) => (
                        <div key={s.id} className="text-xs text-slate-300 bg-black/25 rounded-lg px-3 py-1.5 flex items-center justify-between">
                          <span className="truncate">
                            {s.id}. {s.title}
                          </span>
                          <span className="font-mono text-[10px] text-cyan-300 shrink-0 ml-2">
                            {s.status ?? "pending"}
                          </span>
                        </div>
                      ))}
                    </div>
                  </>
                )}
                {["failed", "cancelled"].includes(task.status) && (
                  <section className="space-y-2 rounded-lg border border-amber-400/20 bg-amber-500/5 p-3">
                    <div className="flex items-center justify-between gap-2">
                      <div>
                        <h4 className="text-xs font-semibold text-amber-100">Failure recovery</h4>
                        <p className="text-[10px] text-slate-400">
                          Analysis proposes options only. Approval and admission are separate; no action runs automatically.
                        </p>
                      </div>
                      {(failureRecoveries[task.id] ?? []).length === 0 && (
                        <button
                          type="button"
                          onClick={() => void assessFailure(task)}
                          disabled={busy}
                          className="rounded-lg border border-amber-400/40 bg-amber-500/15 px-3 py-1.5 text-xs text-amber-100 disabled:opacity-50"
                        >
                          Analyze failure
                        </button>
                      )}
                    </div>
                    {(failureRecoveries[task.id] ?? []).map((recovery) => (
                      <article key={recovery.id} className="space-y-2 rounded-md bg-black/20 p-2.5">
                        <p className="text-[11px] font-mono text-slate-200">
                          {recovery.classification.replaceAll("_", " ")} · {recovery.status}
                          {" · recommended: "}{recovery.recommended_action.replaceAll("_", " ")}
                        </p>
                        <p className="text-[10px] text-slate-400">
                          Evidence: job {recovery.source_job_id}
                          {recovery.source_execution_id ? ` · execution ${recovery.source_execution_id}` : ""}
                          {" · fingerprint "}{recovery.failure_fingerprint.slice(0, 12)}
                        </p>
                        <div className="space-y-1">
                          {recovery.options.map((option) => (
                            <p key={option.action} className="text-[10px] text-slate-300">
                              {option.available ? "Available" : "Blocked"} · {option.action.replaceAll("_", " ")}
                              {option.requires_approval ? " · approval required" : ""}
                              {" — "}{option.explanation}
                            </p>
                          ))}
                        </div>
                        {recovery.replacement_agents.length > 0 && (
                          <p className="text-[10px] text-slate-400">
                            Replacement candidates: {recovery.replacement_agents.map((candidate) =>
                              `${candidate.agent_id} v${candidate.registry_version}`
                            ).join(", ")}
                          </p>
                        )}
                        {recovery.status === "proposed" && (
                          <div className="flex flex-wrap gap-2">
                            {recovery.options
                              .filter((option) => option.available && option.requires_approval)
                              .map((option) => (
                                <button
                                  key={option.action}
                                  type="button"
                                  onClick={() => void decideRecovery(recovery, "approve", option.action)}
                                  disabled={busy}
                                  className="rounded-lg border border-emerald-400/40 bg-emerald-500/15 px-2.5 py-1 text-[10px] text-emerald-100 disabled:opacity-50"
                                >
                                  Approve {option.action.replaceAll("_", " ")}
                                </button>
                              ))}
                            <button
                              type="button"
                              onClick={() => void decideRecovery(recovery, "reject", recovery.recommended_action)}
                              disabled={busy}
                              className="rounded-lg border border-rose-400/40 bg-rose-500/10 px-2.5 py-1 text-[10px] text-rose-200 disabled:opacity-50"
                            >
                              Reject recovery
                            </button>
                          </div>
                        )}
                        {recovery.status === "approved" && (
                          <button
                            type="button"
                            onClick={() => void admitRecovery(recovery)}
                            disabled={busy}
                            className="rounded-lg border border-cyan-400/40 bg-cyan-500/15 px-2.5 py-1 text-[10px] text-cyan-100 disabled:opacity-50"
                          >
                            Admit as revised plan proposal
                          </button>
                        )}
                        {recovery.status === "admitted" && recovery.admitted_task_id && (
                          <p className="text-[10px] text-cyan-200">
                            Revised plan proposal created for task {recovery.admitted_task_id}; review it separately below.
                          </p>
                        )}
                      </article>
                    ))}
                  </section>
                )}
                {taskMemoryContexts.length > 0 && (
                  <details className="rounded-lg border border-violet-400/20 bg-violet-500/5 px-3 py-2">
                    <summary className="cursor-pointer text-[11px] font-mono text-violet-200">
                      RETRIEVED MEMORY ({taskMemoryContexts.length})
                    </summary>
                    <div className="mt-2 space-y-2">
                      {taskMemoryContexts.map((context) => (
                        <article key={context.memory_id} className="rounded-md bg-black/20 px-2.5 py-2">
                          <p className="text-[10px] font-mono uppercase text-slate-400">
                            {context.memory_type} · {context.memory_scope}
                            {context.shared_from_agent_id ? ` · shared from ${context.shared_from_agent_id}` : ""}
                            {" · "}{context.used ? "provided to planner" : "not used"}
                            {" · "}{context.available ? "currently available" : "no longer available"}
                          </p>
                          {context.available && context.content_preview && (
                            <p className="mt-1 text-xs text-slate-200">{context.content_preview}</p>
                          )}
                          <p className="mt-1 text-[10px] text-slate-400">{context.relevance_explanation}</p>
                          {(context.source_task_id || context.source_conversation_id || context.source_message_id) && (
                            <p className="mt-1 text-[10px] text-slate-500">
                              Provenance: {[
                                context.source_task_id ? `task ${context.source_task_id}` : "",
                                context.source_conversation_id ? `conversation ${context.source_conversation_id}` : "",
                                context.source_message_id ? `message ${context.source_message_id}` : "",
                              ].filter(Boolean).join(" · ")}
                            </p>
                          )}
                        </article>
                      ))}
                    </div>
                  </details>
                )}
              </div>
            );
          })}
        </div>
      </div>

      {/* Server-backed Approval Queue */}
      <div className="hud-panel rounded-2xl p-5 space-y-3">
        <div className="flex items-center justify-between gap-3">
          <div className="flex items-center gap-2">
            <ShieldAlert className="w-4 h-4 text-amber-300" />
            <div>
              <h3 className="text-sm font-semibold text-slate-100">Approval Requests</h3>
              <p className="text-[11px] text-slate-400">Review exact action, resource, payload, hash, and request ID before deciding.</p>
            </div>
          </div>
          <button
            type="button"
            onClick={() => void loadAll()}
            className="flex items-center gap-1 rounded-lg border border-cyan-400/30 px-2.5 py-2 text-xs text-cyan-100 hover:bg-cyan-500/10"
          >
            <RefreshCw className="w-3 h-3" /> Refresh
          </button>
        </div>
        {approvalNotice && <p role="status" className="text-xs text-cyan-200">{approvalNotice}</p>}
        <div className="space-y-2">
          {approvals.map((approval) => (
            <article key={approval.id} className="hud-card rounded-xl p-3 space-y-2">
              <div className="flex flex-wrap items-center justify-between gap-2">
                <div className="min-w-0">
                  <p className="text-xs font-semibold text-slate-100">
                    {approval.action_type} <span className="font-normal text-slate-400">· {approval.resource_summary}</span>
                  </p>
                  <p className="break-all font-mono text-[10px] text-cyan-200">Request ID: {approval.id}</p>
                </div>
                <div className="flex items-center gap-2">
                  <span className={`rounded-full px-2 py-1 text-[10px] uppercase ${
                    approval.status === "approved"
                      ? "bg-emerald-500/15 text-emerald-200"
                      : approval.status === "pending"
                        ? "bg-amber-500/15 text-amber-200"
                        : "bg-slate-500/15 text-slate-300"
                  }`}>
                    {approval.status}
                  </span>
                  {approval.status === "pending" && (
                    <>
                      <button
                        type="button"
                        disabled={busy}
                        onClick={async () => {
                          setBusy(true);
                          try {
                            await orbitApi.decideApproval(approval.id, "approve");
                            await loadAll();
                          } catch (caught) {
                            setApprovalNotice(caught instanceof Error ? caught.message : "Approval decision failed.");
                          } finally {
                            setBusy(false);
                          }
                        }}
                        className="rounded-lg border border-emerald-400/30 px-2 py-1 text-[10px] text-emerald-200 disabled:opacity-50"
                      >
                        Approve this ID
                      </button>
                      <button
                        type="button"
                        disabled={busy}
                        onClick={async () => {
                          setBusy(true);
                          try {
                            await orbitApi.decideApproval(approval.id, "deny");
                            await loadAll();
                          } catch (caught) {
                            setApprovalNotice(caught instanceof Error ? caught.message : "Approval decision failed.");
                          } finally {
                            setBusy(false);
                          }
                        }}
                        className="rounded-lg border border-rose-400/30 px-2 py-1 text-[10px] text-rose-200 disabled:opacity-50"
                      >
                        Deny
                      </button>
                    </>
                  )}
                  {isToolApproval(approval) && (
                    <button
                      type="button"
                      disabled={busy}
                      onClick={() => void executeApprovedTool(approval)}
                      className="rounded-lg border border-cyan-400/35 bg-cyan-500/10 px-2 py-1 text-[10px] text-cyan-100 disabled:opacity-50"
                    >
                      Execute exact action
                    </button>
                  )}
                </div>
              </div>
              <p className="break-all font-mono text-[10px] text-slate-500">Action hash: {approval.action_hash}</p>
              <details>
                <summary className="cursor-pointer text-[10px] text-slate-300">Exact authorized payload</summary>
                <pre className="mt-2 max-h-40 overflow-auto whitespace-pre-wrap break-words rounded-lg bg-black/30 p-2 text-[10px] text-slate-200">
                  {JSON.stringify(parseApprovalPayload(approval) ?? approval.payload_json, null, 2)}
                </pre>
              </details>
            </article>
          ))}
          {approvals.length === 0 && (
            <p className="text-xs text-slate-500">No approval requests recorded.</p>
          )}
        </div>
      </div>

      {/* Desktop Control Allowlist */}
      <div className="grid grid-cols-1 lg:grid-cols-2 gap-4">
        <div className="hud-panel rounded-2xl p-5 space-y-3">
          <div className="flex items-center gap-2">
            <Terminal className="w-4 h-4 text-cyan-300" />
            <h3 className="text-sm font-semibold text-slate-100">Allowlisted Desktop Controls</h3>
          </div>
          <div className="flex flex-wrap gap-2">
            <button
              onClick={() => handleQuickTool("system_status")}
              className="hud-card hover:border-cyan-400/45 px-3 py-2 rounded-xl text-xs text-slate-200"
            >
              Run System Check
            </button>
            <button
              onClick={() => handleQuickTool("analyze_project")}
              className="hud-card hover:border-cyan-400/45 px-3 py-2 rounded-xl text-xs text-slate-200"
            >
              Analyze Workspace
            </button>
            <button
              onClick={() => handleQuickTool("list_allowed_apps")}
              className="hud-card hover:border-cyan-400/45 px-3 py-2 rounded-xl text-xs text-slate-200"
            >
              Show Allowed Apps
            </button>
          </div>
          <div className="flex gap-2 pt-1">
            <select
              value={appChoice}
              onChange={(e) => setAppChoice(e.target.value)}
              className="hud-card rounded-xl px-3 py-2 text-xs text-slate-200 outline-none flex-1"
            >
              {["notepad", "calculator", "explorer", "vscode", "terminal", "paint", "task_manager"].map((app) => (
                <option key={app} value={app}>
                  {app}
                </option>
              ))}
            </select>
            <button
              onClick={() => handleQuickTool("launch_app", { app_name: appChoice })}
              className="px-3.5 py-2 rounded-xl bg-amber-500/20 border border-amber-400/40 text-amber-100 text-xs font-medium"
            >
              Request Approval
            </button>
          </div>
          <p className="text-[11px] text-slate-500">
            {tools.length} registered tools. Arbitrary shell execution is permanently disabled.
          </p>
        </div>

        <div className="hud-panel rounded-2xl p-5 space-y-2.5">
          <div className="flex items-center gap-2">
            <CheckCircle2 className="w-4 h-4 text-emerald-400" />
            <h3 className="text-sm font-semibold text-slate-100">Execution Audit Log</h3>
          </div>
          <div className="max-h-56 overflow-y-auto space-y-1.5 pr-1">
            {history.map((h) => (
              <div key={h.id} className="hud-card rounded-lg px-3 py-2 text-xs flex items-center justify-between gap-2">
                <span className="font-mono text-cyan-200 truncate">{h.tool_name}</span>
                <span
                  className={`font-mono text-[10px] ${
                    h.execution_status === "success"
                      ? "text-emerald-400"
                      : h.execution_status === "blocked"
                      ? "text-amber-300"
                      : "text-rose-400"
                  }`}
                >
                  {h.execution_status.toUpperCase()} · {h.approval_status}
                </span>
              </div>
            ))}
            {history.length === 0 && (
              <p className="text-xs text-slate-500">No tool executions recorded yet.</p>
            )}
          </div>
        </div>
      </div>
    </div>
  );
}
