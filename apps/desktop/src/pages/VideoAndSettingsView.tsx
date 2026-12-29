import { useCallback, useEffect, useState } from "react";
import {
  Download,
  Film,
  Plus,
  ShieldCheck,
  Smartphone,
  Sparkles,
  Trash2,
  Video,
} from "lucide-react";
import { API_BASE, orbitApi } from "../services/api";
import type { HealthResponse, PairedDevice, ProviderInfo, VideoProject } from "../types/orbit";

export function VideoStudioView({ ffmpegAvailable }: { ffmpegAvailable: boolean }) {
  const [projects, setProjects] = useState<VideoProject[]>([]);
  const [title, setTitle] = useState("");
  const [topic, setTopic] = useState("");
  const [platform, setPlatform] = useState("youtube_shorts");
  const [duration, setDuration] = useState(15);
  const [busyId, setBusyId] = useState<string | null>(null);

  const load = useCallback(async () => {
    setProjects(await orbitApi.listVideoProjects());
  }, []);

  useEffect(() => {
    load().catch(() => {});
  }, [load]);

  const handleCreate = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!title.trim()) return;
    await orbitApi.createVideoProject({
      title,
      topic: topic || title,
      platform,
      duration_seconds: duration,
      language: "en",
    });
    setTitle("");
    setTopic("");
    load();
  };

  return (
    <div className="h-full flex flex-col gap-4 overflow-y-auto pr-1">
      <div className="hud-panel rounded-2xl p-5 space-y-3">
        <div className="flex items-center justify-between gap-2">
          <div className="flex items-center gap-2">
            <Video className="w-5 h-5 text-cyan-300" />
            <div>
              <h2 className="text-base font-semibold text-slate-100">ORBIT Video Studio</h2>
              <p className="text-xs text-slate-400">
                Write AI scripts, export SRT captions, and render local MP4 preview videos using FFmpeg.
              </p>
            </div>
          </div>
          <span
            className={`text-[11px] font-mono px-3 py-1 rounded-full border ${
              ffmpegAvailable
                ? "text-emerald-300 bg-emerald-500/10 border-emerald-400/30"
                : "text-amber-300 bg-amber-500/10 border-amber-400/30"
            }`}
          >
            {ffmpegAvailable ? "FFMPEG READY" : "FFMPEG MISSING"}
          </span>
        </div>

        <form onSubmit={handleCreate} className="grid grid-cols-1 md:grid-cols-12 gap-2.5">
          <input
            value={title}
            onChange={(e) => setTitle(e.target.value)}
            placeholder="Video title"
            className="md:col-span-4 hud-card rounded-xl px-3 py-2 text-sm text-slate-100 outline-none"
          />
          <input
            value={topic}
            onChange={(e) => setTopic(e.target.value)}
            placeholder="Hook / topic"
            className="md:col-span-4 hud-card rounded-xl px-3 py-2 text-sm text-slate-100 outline-none"
          />
          <select
            value={platform}
            onChange={(e) => setPlatform(e.target.value)}
            className="md:col-span-2 hud-card rounded-xl px-2 py-2 text-xs text-slate-200 outline-none"
          >
            <option value="youtube_shorts">Shorts (9:16)</option>
            <option value="instagram_reel">Reels (9:16)</option>
            <option value="youtube">YouTube (16:9)</option>
            <option value="linkedin">LinkedIn (16:9)</option>
          </select>
          <input
            type="number"
            min={5}
            max={600}
            value={duration}
            onChange={(e) => setDuration(Number(e.target.value))}
            className="md:col-span-1 hud-card rounded-xl px-2 py-2 text-xs text-slate-100 outline-none"
          />
          <button
            type="submit"
            className="md:col-span-1 bg-cyan-500/20 border border-cyan-400/40 text-cyan-100 rounded-xl flex items-center justify-center"
            title="Create project"
          >
            <Plus className="w-4 h-4" />
          </button>
        </form>
      </div>

      <div className="space-y-3">
        {projects.map((p) => (
          <div key={p.id} className="hud-panel rounded-2xl p-4 space-y-3">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <div>
                <h3 className="text-sm font-semibold text-slate-100">{p.title}</h3>
                <p className="text-[11px] font-mono text-slate-400">
                  {p.platform.toUpperCase()} · {p.duration_seconds}s · STATUS: {p.status.toUpperCase()}
                </p>
              </div>
              <div className="flex items-center gap-2">
                <button
                  disabled={busyId === p.id}
                  onClick={async () => {
                    setBusyId(p.id);
                    try {
                      await orbitApi.generateVideoScript(p.id);
                      load();
                    } finally {
                      setBusyId(null);
                    }
                  }}
                  className="px-3 py-1.5 rounded-lg bg-cyan-500/20 border border-cyan-400/35 text-xs text-cyan-100 flex items-center gap-1"
                >
                  <Sparkles className="w-3.5 h-3.5" /> Script
                </button>
                <a
                  href={orbitApi.videoSrtUrl(p.id)}
                  target="_blank"
                  rel="noreferrer"
                  className="hud-card px-2.5 py-1.5 rounded-lg text-xs text-slate-200 flex items-center gap-1"
                >
                  <Download className="w-3.5 h-3.5" /> SRT
                </a>
                <button
                  disabled={busyId === p.id}
                  onClick={async () => {
                    setBusyId(p.id);
                    try {
                      await orbitApi.renderVideo(p.id);
                      load();
                    } finally {
                      setBusyId(null);
                    }
                  }}
                  className="px-3 py-1.5 rounded-lg bg-emerald-500/20 border border-emerald-400/40 text-xs text-emerald-200 flex items-center gap-1"
                >
                  <Film className="w-3.5 h-3.5" /> {busyId === p.id ? "Working..." : "Render MP4"}
                </button>
                <button
                  onClick={() => orbitApi.deleteVideoProject(p.id).then(load)}
                  className="text-slate-500 hover:text-rose-400"
                >
                  <Trash2 className="w-4 h-4" />
                </button>
              </div>
            </div>

            {p.script_text && (
              <pre className="whitespace-pre-wrap font-sans text-xs text-slate-300 bg-black/25 rounded-xl p-3">
                {p.script_text}
              </pre>
            )}

            {(p.output_path || p.render_log) && (
              <div className="text-[11px] font-mono text-emerald-300/90 bg-emerald-500/10 border border-emerald-400/20 rounded-xl px-3 py-2">
                {p.render_log}
                {p.output_path && <div className="text-slate-300 mt-1 break-all">FILE: {p.output_path}</div>}
              </div>
            )}
          </div>
        ))}
      </div>
    </div>
  );
}

export function SettingsView({ health }: { health: HealthResponse | null }) {
  const [devices, setDevices] = useState<PairedDevice[]>([]);
  const [providers, setProviders] = useState<ProviderInfo[]>([]);
  const [deviceName, setDeviceName] = useState("My Android Phone");

  const load = useCallback(async () => {
    const [d, p] = await Promise.all([orbitApi.listPairedDevices(), orbitApi.providers()]);
    setDevices(d);
    setProviders(p);
  }, []);

  useEffect(() => {
    load().catch(() => {});
  }, [load]);

  const handlePair = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!deviceName.trim()) return;
    await orbitApi.pairDevice({
      device_name: deviceName,
      platform: "android",
      permissions: "chat,voice,memory_read",
    });
    load();
  };

  return (
    <div className="h-full flex flex-col gap-4 overflow-y-auto pr-1">
      <div className="hud-panel rounded-2xl p-5 space-y-3">
        <div className="flex items-center gap-2">
          <Smartphone className="w-5 h-5 text-cyan-300" />
          <div>
            <h2 className="text-base font-semibold text-slate-100">Android Companion Pairing</h2>
            <p className="text-xs text-slate-400">
              Generate scoped pairing codes for the Expo React Native companion app in <code>apps/android</code>.
            </p>
          </div>
        </div>

        <form onSubmit={handlePair} className="flex gap-2.5">
          <input
            value={deviceName}
            onChange={(e) => setDeviceName(e.target.value)}
            placeholder="Device name"
            className="flex-1 hud-card rounded-xl px-3.5 py-2 text-sm text-slate-100 outline-none"
          />
          <button
            type="submit"
            className="bg-cyan-500/20 border border-cyan-400/40 text-cyan-100 rounded-xl px-4 py-2 text-xs font-medium"
          >
            Generate Pairing Code
          </button>
        </form>

        <div className="space-y-2">
          {devices.map((d) => (
            <div key={d.id} className="hud-card rounded-xl px-4 py-3 flex items-center justify-between gap-3">
              <div>
                <p className="text-sm font-medium text-slate-100">{d.device_name}</p>
                <p className="text-[11px] font-mono text-cyan-300">
                  CODE: {d.pairing_code} · PERMS: {d.permissions}
                </p>
              </div>
              <button
                onClick={() => orbitApi.revokeDevice(d.id).then(load)}
                className="text-xs text-rose-300 hover:text-rose-200 border border-rose-500/30 rounded-lg px-2.5 py-1"
              >
                Revoke
              </button>
            </div>
          ))}
        </div>
      </div>

      <div className="hud-panel rounded-2xl p-5 space-y-3">
        <div className="flex items-center gap-2">
          <ShieldCheck className="w-5 h-5 text-emerald-400" />
          <h2 className="text-base font-semibold text-slate-100">AI Providers & Security Posture</h2>
        </div>

        <div className="grid grid-cols-1 md:grid-cols-2 gap-3">
          {providers.map((p) => (
            <div key={p.name} className="hud-card rounded-xl p-4 space-y-1.5">
              <div className="flex items-center justify-between">
                <span className="text-sm font-semibold text-slate-100 uppercase">{p.name}</span>
                <span
                  className={`text-[10px] font-mono px-2 py-0.5 rounded-full ${
                    p.available
                      ? "bg-emerald-500/15 text-emerald-300"
                      : "bg-slate-500/20 text-slate-400"
                  }`}
                >
                  {p.available ? "AVAILABLE" : "INACTIVE"}
                </span>
              </div>
              <p className="text-xs text-slate-400">{p.details}</p>
              {p.models.length > 0 && (
                <p className="text-[11px] font-mono text-cyan-300">Models: {p.models.join(", ")}</p>
              )}
            </div>
          ))}
        </div>

        <div className="text-xs text-slate-400 pt-2 border-t border-cyan-500/10">
          ORBIT v{health?.version ?? "0.2.0"} uses <code>{API_BASE}</code>, keeps
          secrets outside Git, and routes private memory strictly to local inference.
        </div>
      </div>
    </div>
  );
}
