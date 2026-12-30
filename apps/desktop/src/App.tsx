import { useCallback, useEffect, useState } from "react";
import { RefreshCw } from "lucide-react";
import { Sidebar } from "./components/Sidebar";
import { SecurityControls } from "./components/SecurityControls";
import { EmailView, FreelanceView, SocialView } from "./pages/BusinessHubsView";
import { CommandView } from "./pages/CommandView";
import { AuditView } from "./pages/AuditView";
import { AgentsView, MemoryView } from "./pages/MemoryAndAgentsView";
import { SettingsView, VideoStudioView } from "./pages/VideoAndSettingsView";
import { API_BASE, API_ERROR_EVENT, ApiError, orbitApi } from "./services/api";
import type { HealthResponse, NavSection } from "./types/orbit";

export default function App() {
  const [section, setSection] = useState<NavSection>("command");
  const [health, setHealth] = useState<HealthResponse | null>(null);
  const [online, setOnline] = useState(false);
  const [apiError, setApiError] = useState("");
  const [authorized, setAuthorized] = useState(false);

  const checkHealth = useCallback(async () => {
    try {
      const h = await orbitApi.health();
      setHealth(h);
      setOnline(true);
    } catch (caught) {
      setOnline(false);
      setApiError(caught instanceof ApiError ? caught.message : "Unable to connect to the ORBIT backend.");
    }
  }, []);

  useEffect(() => {
    checkHealth();
    const id = window.setInterval(checkHealth, 15000);
    return () => window.clearInterval(id);
  }, [checkHealth]);

  useEffect(() => {
    const handleApiError = (event: Event) => {
      const detail = (event as CustomEvent<{ status: number | null; message: string }>).detail;
      setApiError(
        detail.status === 401
          ? "Backend authentication failed. Enter the configured ORBIT_API_TOKEN in the safety panel."
          : detail.message
      );
    };
    window.addEventListener(API_ERROR_EVENT, handleApiError);
    return () => window.removeEventListener(API_ERROR_EVENT, handleApiError);
  }, []);

  return (
    <div className="h-screen w-screen flex overflow-hidden text-slate-100">
      <Sidebar active={section} onSelect={setSection} health={health} online={online} />

      <main className="flex-1 flex flex-col min-w-0 p-4 gap-3 overflow-hidden">
        <SecurityControls onAuthorizationChange={setAuthorized} />

        {!online && (
          <div className="rounded-xl border border-amber-400/40 bg-amber-500/10 px-4 py-2 text-xs text-amber-200 flex items-center justify-between gap-2 shrink-0">
            <span>
              Backend API at <code>{API_BASE}</code> is offline. Start the FastAPI service inside <code>backend/</code>.
            </span>
            <button
              onClick={checkHealth}
              className="flex items-center gap-1 px-2.5 py-1 rounded-lg bg-amber-500/20 hover:bg-amber-500/30 border border-amber-400/40"
            >
              <RefreshCw className="w-3 h-3" /> Retry
            </button>
          </div>
        )}

        {apiError && online && (
          <div role="alert" className="rounded-xl border border-rose-500/40 bg-rose-500/10 px-4 py-2 text-xs text-rose-200 flex items-center justify-between gap-3 shrink-0">
            <span>{apiError}</span>
            <button type="button" onClick={() => setApiError("")} className="shrink-0 underline">
              Dismiss
            </button>
          </div>
        )}

        <div className="flex-1 min-h-0">
          {!authorized ? (
            <div className="hud-panel flex h-full items-center justify-center rounded-2xl p-8 text-center text-sm text-slate-400">
              Authorize the backend in the safety panel before using ORBIT services.
            </div>
          ) : (
            <>
              {section === "command" && <CommandView health={health} online={online} />}
              {section === "memory" && <MemoryView />}
              {section === "agents" && <AgentsView />}
              {section === "email" && <EmailView />}
              {section === "freelance" && <FreelanceView />}
              {section === "social" && <SocialView />}
              {section === "video" && <VideoStudioView ffmpegAvailable={Boolean(health?.ffmpeg_available)} />}
              {section === "audit" && <AuditView />}
              {section === "settings" && <SettingsView health={health} />}
            </>
          )}
        </div>
      </main>
    </div>
  );
}
