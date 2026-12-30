import { useCallback, useEffect, useState } from "react";
import { RefreshCw } from "lucide-react";
import { ApiError, orbitApi } from "../services/api";
import type { ToolExecution } from "../types/orbit";

function prettyJson(value: string): string {
  try {
    return JSON.stringify(JSON.parse(value) as unknown, null, 2);
  } catch {
    return value || "{}";
  }
}

function statusColor(status: string): string {
  if (status === "success") return "text-emerald-300";
  if (status === "blocked" || status === "failed") return "text-rose-300";
  return "text-amber-300";
}

export function AuditView() {
  const [entries, setEntries] = useState<ToolExecution[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");

  const refresh = useCallback(async () => {
    setLoading(true);
    setError("");
    try {
      setEntries(await orbitApi.toolHistory());
    } catch (caught) {
      setError(caught instanceof ApiError ? caught.message : "Unable to load the audit log.");
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    void refresh();
  }, [refresh]);

  return (
    <section className="h-full min-h-0 flex flex-col gap-4">
      <header className="flex items-center justify-between gap-4 shrink-0">
        <div>
          <p className="text-[11px] font-mono tracking-[0.25em] text-cyan-300">SECURITY / HISTORY</p>
          <h2 className="text-xl font-semibold text-slate-100 mt-1">Execution audit log</h2>
          <p className="text-xs text-slate-400 mt-1">Most recent 50 tool and policy events. Entries are append-only.</p>
        </div>
        <button
          type="button"
          onClick={() => void refresh()}
          disabled={loading}
          className="inline-flex items-center gap-2 rounded-lg border border-cyan-400/25 bg-cyan-400/10 px-3 py-2 text-xs text-cyan-100 disabled:opacity-50"
        >
          <RefreshCw className={`h-3.5 w-3.5 ${loading ? "animate-spin" : ""}`} /> Refresh
        </button>
      </header>

      {error && <div role="alert" className="rounded-xl border border-rose-400/30 bg-rose-400/10 p-3 text-sm text-rose-200">{error}</div>}

      <div className="min-h-0 flex-1 overflow-auto space-y-3 pr-1">
        {!loading && !error && entries.length === 0 && (
          <div className="hud-card rounded-xl p-6 text-sm text-slate-400">No audited executions yet.</div>
        )}
        {entries.map((entry) => (
          <article key={entry.id} className="hud-card rounded-xl p-4">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <div className="flex flex-wrap items-center gap-x-3 gap-y-1">
                <h3 className="font-mono text-sm text-cyan-100">{entry.tool_name}</h3>
                <span className={`text-[10px] uppercase tracking-wider ${statusColor(entry.execution_status)}`}>
                  {entry.execution_status}
                </span>
                <span className="text-[10px] uppercase tracking-wider text-slate-400">
                  approval: {entry.approval_status}
                </span>
              </div>
              <time className="text-[11px] text-slate-500" dateTime={entry.created_at}>
                {new Date(entry.created_at).toLocaleString()}
              </time>
            </div>
            <div className="mt-3 grid gap-3 lg:grid-cols-2">
              <div>
                <p className="mb-1 text-[10px] font-mono uppercase tracking-wider text-slate-500">Input</p>
                <pre className="max-h-36 overflow-auto whitespace-pre-wrap break-words rounded-lg bg-black/20 p-2 text-[11px] text-slate-300">{prettyJson(entry.input_json)}</pre>
              </div>
              <div>
                <p className="mb-1 text-[10px] font-mono uppercase tracking-wider text-slate-500">Result</p>
                <pre className="max-h-36 overflow-auto whitespace-pre-wrap break-words rounded-lg bg-black/20 p-2 text-[11px] text-slate-300">{prettyJson(entry.output_json)}</pre>
              </div>
            </div>
          </article>
        ))}
      </div>
    </section>
  );
}
