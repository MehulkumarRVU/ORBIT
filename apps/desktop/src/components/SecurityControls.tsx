import { useCallback, useEffect, useState } from "react";
import { LockKeyhole, Power, RefreshCw, ShieldAlert, ShieldCheck } from "lucide-react";
import { ApiError, orbitApi } from "../services/api";
import type { SecurityStatus } from "../types/orbit";

interface SecurityControlsProps {
  onAuthorizationChange: (authorized: boolean) => void;
}

export function SecurityControls({ onAuthorizationChange }: SecurityControlsProps) {
  const [status, setStatus] = useState<SecurityStatus | null>(null);
  const [authRequired, setAuthRequired] = useState(false);
  const [tokenInput, setTokenInput] = useState("");
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const [resumeOpen, setResumeOpen] = useState(false);
  const [resumeConfirmed, setResumeConfirmed] = useState(false);

  const refreshStatus = useCallback(async () => {
    try {
      const current = await orbitApi.securityStatus();
      setStatus(current);
      setAuthRequired(false);
      setError("");
      onAuthorizationChange(true);
    } catch (caught) {
      const apiError = caught instanceof ApiError ? caught : new ApiError("Unable to read backend security status.");
      setStatus(null);
      onAuthorizationChange(false);
      if (apiError.status === 401) {
        orbitApi.setApiToken(null);
        setAuthRequired(true);
        setError("Enter the backend ORBIT_API_TOKEN to authorize this desktop session.");
      } else {
        setError(apiError.message);
      }
    }
  }, [onAuthorizationChange]);

  useEffect(() => {
    if (authRequired) return;
    void refreshStatus();
    const timer = window.setInterval(() => void refreshStatus(), 5000);
    return () => window.clearInterval(timer);
  }, [authRequired, refreshStatus]);

  const handleAuthenticate = async (event: React.FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    const candidate = tokenInput.trim();
    setTokenInput("");
    if (!candidate) return;

    setBusy(true);
    setError("");
    orbitApi.setApiToken(candidate);
    try {
      const current = await orbitApi.securityStatus();
      setStatus(current);
      setAuthRequired(false);
      onAuthorizationChange(true);
    } catch (caught) {
      orbitApi.setApiToken(null);
      setStatus(null);
      onAuthorizationChange(false);
      setAuthRequired(caught instanceof ApiError && caught.status === 401);
      setError(
        caught instanceof ApiError && caught.status === 401
          ? "Authentication failed. Check the backend ORBIT_API_TOKEN."
          : caught instanceof Error
            ? caught.message
            : "Unable to authenticate with the ORBIT backend."
      );
    } finally {
      setBusy(false);
    }
  };

  const handleEmergencyStop = async () => {
    setBusy(true);
    setError("");
    try {
      await orbitApi.emergencyStop("Emergency Stop activated from the desktop HUD.");
      await refreshStatus();
    } catch (caught) {
      setError(caught instanceof Error ? caught.message : "Emergency Stop request failed.");
    } finally {
      setBusy(false);
    }
  };

  const handleResume = async () => {
    if (!resumeConfirmed) return;
    setBusy(true);
    setError("");
    try {
      const resumed = await orbitApi.resumeOperations("Owner explicitly resumed operations from the desktop HUD.");
      setStatus(resumed);
      setResumeOpen(false);
      setResumeConfirmed(false);
    } catch (caught) {
      setError(caught instanceof Error ? caught.message : "Resume request failed.");
    } finally {
      setBusy(false);
    }
  };

  const stopped = status?.mode === "emergency_stopped";
  const canControl = status !== null && !busy;

  return (
    <>
      <section
        className={`hud-panel shrink-0 rounded-2xl px-4 py-3 flex flex-wrap items-center justify-between gap-3 border ${
          stopped ? "border-rose-500/60 bg-rose-950/30" : "border-cyan-500/20"
        }`}
        aria-label="Backend safety controls"
      >
        <div className="flex items-center gap-3 min-w-0">
          {stopped ? (
            <ShieldAlert className="w-5 h-5 text-rose-300 shrink-0" />
          ) : status ? (
            <ShieldCheck className="w-5 h-5 text-emerald-300 shrink-0" />
          ) : (
            <LockKeyhole className="w-5 h-5 text-amber-300 shrink-0" />
          )}
          <div className="min-w-0">
            <p className={`text-xs font-semibold tracking-wider ${stopped ? "text-rose-200" : "text-slate-100"}`}>
              {stopped
                ? "EMERGENCY STOP ACTIVE"
                : status
                  ? "OPERATIONS ACTIVE"
                  : authRequired
                    ? "BACKEND AUTHORIZATION REQUIRED"
                    : "BACKEND SECURITY STATE UNAVAILABLE"}
            </p>
            <p className="text-[11px] text-slate-400 truncate">
              {status
                ? stopped
                  ? `${status.reason || "Operations are paused."} · ${status.pending_approvals} approval(s) pending`
                  : `Backend verified · ${status.auth_mode} · ${status.pending_approvals} approval(s) pending`
                : error || "Waiting for an authenticated backend security status."}
            </p>
          </div>
        </div>

        <div className="flex items-center gap-2">
          {status && !stopped && (
            <button
              type="button"
              onClick={() => void handleEmergencyStop()}
              disabled={!canControl}
              className="flex items-center gap-1.5 rounded-lg border border-rose-400/50 bg-rose-500/20 px-3 py-2 text-xs font-semibold text-rose-100 hover:bg-rose-500/35 disabled:opacity-50"
            >
              <Power className="w-3.5 h-3.5" />
              {busy ? "STOPPING..." : "EMERGENCY STOP"}
            </button>
          )}
          {stopped && (
            <button
              type="button"
              onClick={() => {
                setResumeConfirmed(false);
                setResumeOpen(true);
              }}
              disabled={!canControl}
              className="rounded-lg border border-amber-400/50 bg-amber-500/15 px-3 py-2 text-xs font-semibold text-amber-100 hover:bg-amber-500/25 disabled:opacity-50"
            >
              Resume Operations
            </button>
          )}
          {!status && !authRequired && (
            <button
              type="button"
              onClick={() => void refreshStatus()}
              className="flex items-center gap-1 rounded-lg border border-cyan-400/30 px-2.5 py-2 text-xs text-cyan-100 hover:bg-cyan-500/10"
            >
              <RefreshCw className="w-3 h-3" /> Retry
            </button>
          )}
        </div>

        {authRequired && (
          <form onSubmit={handleAuthenticate} className="flex w-full flex-wrap items-center gap-2">
            <label htmlFor="orbit-api-token" className="sr-only">
              Backend ORBIT API token
            </label>
            <input
              id="orbit-api-token"
              type="password"
              autoComplete="off"
              value={tokenInput}
              onChange={(event) => setTokenInput(event.target.value)}
              placeholder="Enter backend ORBIT_API_TOKEN"
              className="hud-card min-w-64 flex-1 rounded-lg px-3 py-2 text-xs text-slate-100 outline-none focus:border-cyan-400/50"
            />
            <button
              type="submit"
              disabled={busy || !tokenInput.trim()}
              className="rounded-lg border border-cyan-400/40 bg-cyan-500/15 px-3 py-2 text-xs text-cyan-100 hover:bg-cyan-500/25 disabled:opacity-50"
            >
              {busy ? "AUTHENTICATING..." : "Connect"}
            </button>
            <span className="text-[10px] text-slate-500">Used in memory for this session only.</span>
          </form>
        )}

        {error && !authRequired && (
          <p role="alert" className="w-full text-xs text-rose-200">
            {error}
          </p>
        )}
      </section>

      {resumeOpen && (
        <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/75 p-4">
          <section
            role="dialog"
            aria-modal="true"
            aria-labelledby="resume-title"
            className="hud-panel w-full max-w-lg rounded-2xl border border-amber-400/40 p-5 shadow-2xl"
          >
            <h2 id="resume-title" className="text-base font-semibold text-amber-100">
              Resume ORBIT operations?
            </h2>
            <p className="mt-2 text-sm text-slate-300">
              Resuming re-enables backend-authorized operations. The backend will verify your API token and
              requires explicit confirmation.
            </p>
            <label className="mt-4 flex items-start gap-2 text-xs text-slate-200">
              <input
                type="checkbox"
                checked={resumeConfirmed}
                onChange={(event) => setResumeConfirmed(event.target.checked)}
                className="mt-0.5 accent-amber-400"
              />
              I confirm that ORBIT may resume operations.
            </label>
            {error && <p role="alert" className="mt-3 text-xs text-rose-200">{error}</p>}
            <div className="mt-5 flex justify-end gap-2">
              <button
                type="button"
                onClick={() => setResumeOpen(false)}
                className="rounded-lg border border-white/15 px-3 py-2 text-xs text-slate-300 hover:bg-white/5"
              >
                Cancel
              </button>
              <button
                type="button"
                onClick={() => void handleResume()}
                disabled={!resumeConfirmed || busy}
                className="rounded-lg border border-amber-400/50 bg-amber-500/20 px-3 py-2 text-xs font-semibold text-amber-100 hover:bg-amber-500/30 disabled:opacity-50"
              >
                {busy ? "RESUMING..." : "Confirm Resume"}
              </button>
            </div>
          </section>
        </div>
      )}
    </>
  );
}
