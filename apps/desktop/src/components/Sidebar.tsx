import {
  Brain,
  Briefcase,
  Cpu,
  ClipboardList,
  Mail,
  MessageSquare,
  Share2,
  Smartphone,
  Video,
} from "lucide-react";
import type { HealthResponse, NavSection } from "../types/orbit";

interface SidebarProps {
  active: NavSection;
  onSelect: (section: NavSection) => void;
  health: HealthResponse | null;
  online: boolean;
}

const ITEMS: Array<{ id: NavSection; label: string; icon: typeof MessageSquare }> = [
  { id: "command", label: "Command", icon: MessageSquare },
  { id: "memory", label: "Memory", icon: Brain },
  { id: "agents", label: "Agents & Tools", icon: Cpu },
  { id: "email", label: "Email", icon: Mail },
  { id: "freelance", label: "Freelance", icon: Briefcase },
  { id: "social", label: "Social", icon: Share2 },
  { id: "video", label: "Video Studio", icon: Video },
  { id: "audit", label: "Audit Log", icon: ClipboardList },
  { id: "settings", label: "Android & Core", icon: Smartphone },
];

export function Sidebar({ active, onSelect, health, online }: SidebarProps) {
  return (
    <aside className="hud-panel w-60 shrink-0 flex flex-col justify-between border-r border-cyan-500/15 px-3 py-4">
      <div>
        <div className="flex items-center gap-3 px-2 pb-5 mb-3 border-b border-cyan-500/15">
          <div className="w-9 h-9 rounded-xl bg-gradient-to-br from-cyan-400/25 to-blue-600/25 border border-cyan-400/40 flex items-center justify-center">
            <span className="w-3 h-3 rounded-full bg-cyan-300 shadow-[0_0_12px_rgba(34,211,238,0.85)]" />
          </div>
          <div>
            <h1 className="text-sm font-semibold tracking-[0.2em] text-cyan-100">ORBIT</h1>
            <p className="text-[10px] font-mono text-slate-400">PERSONAL AI OS v{health?.version ?? "0.2.0"}</p>
          </div>
        </div>

        <nav className="space-y-1">
          {ITEMS.map((item) => {
            const Icon = item.icon;
            const isActive = active === item.id;
            return (
              <button
                key={item.id}
                onClick={() => onSelect(item.id)}
                className={`w-full flex items-center gap-3 px-3 py-2.5 rounded-xl text-sm transition-all ${
                  isActive
                    ? "bg-cyan-500/15 text-cyan-200 border border-cyan-400/35 shadow-[0_0_18px_rgba(34,211,238,0.08)]"
                    : "text-slate-400 hover:text-slate-100 hover:bg-white/5 border border-transparent"
                }`}
              >
                <Icon className={`w-4 h-4 ${isActive ? "text-cyan-300" : "text-slate-400"}`} />
                <span className="font-medium">{item.label}</span>
              </button>
            );
          })}
        </nav>
      </div>

      <div className="hud-card rounded-xl p-3 space-y-2 text-[11px] font-mono">
        <div className="flex items-center justify-between">
          <span className="text-slate-400">CORE API</span>
          <span className={`flex items-center gap-1.5 ${online ? "text-emerald-400" : "text-rose-400"}`}>
            <span className={`w-2 h-2 rounded-full ${online ? "bg-emerald-400" : "bg-rose-400"}`} />
            {online ? "ONLINE" : "OFFLINE"}
          </span>
        </div>
        <div className="flex items-center justify-between">
          <span className="text-slate-400">OLLAMA</span>
          <span className={health?.ollama_available ? "text-cyan-300" : "text-amber-400"}>
            {health?.ollama_available ? `${health.ollama_models.length} MODEL(S)` : "STANDBY"}
          </span>
        </div>
        <div className="flex items-center justify-between">
          <span className="text-slate-400">FFMPEG</span>
          <span className={health?.ffmpeg_available ? "text-emerald-300" : "text-slate-500"}>
            {health?.ffmpeg_available ? "READY" : "MISSING"}
          </span>
        </div>
        <div className="flex items-center justify-between">
          <span className="text-slate-400">COST</span>
          <span className="text-cyan-200">₹0 LOCAL-FIRST</span>
        </div>
      </div>
    </aside>
  );
}
