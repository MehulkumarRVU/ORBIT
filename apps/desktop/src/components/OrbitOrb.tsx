import type { OrbState } from "../types/orbit";

interface OrbitOrbProps {
  state: OrbState;
  size?: "sm" | "md";
}

const STATE_STYLES: Record<OrbState, { glow: string; ring: string; label: string; dot: string }> = {
  idle: {
    glow: "from-cyan-400/35 via-sky-500/20 to-blue-600/25",
    ring: "border-cyan-400/45",
    label: "STANDBY",
    dot: "bg-cyan-400",
  },
  listening: {
    glow: "from-emerald-400/45 via-cyan-400/30 to-teal-500/35",
    ring: "border-emerald-400/70",
    label: "LISTENING",
    dot: "bg-emerald-400",
  },
  thinking: {
    glow: "from-amber-400/40 via-cyan-400/25 to-blue-500/35",
    ring: "border-amber-300/65",
    label: "PROCESSING",
    dot: "bg-amber-300",
  },
  speaking: {
    glow: "from-sky-300/50 via-cyan-400/35 to-indigo-500/40",
    ring: "border-sky-300/80",
    label: "SPEAKING",
    dot: "bg-sky-300",
  },
};

export function OrbitOrb({ state, size = "md" }: OrbitOrbProps) {
  const s = STATE_STYLES[state];
  const dim = size === "sm" ? "w-12 h-12" : "w-20 h-20";

  return (
    <div className="flex flex-col items-center gap-1.5 select-none">
      <div className={`relative ${dim} flex items-center justify-center`}>
        <div
          className={`absolute inset-0 rounded-full bg-gradient-to-tr ${s.glow} blur-md transition-all duration-500 ${
            state !== "idle" ? "scale-125 opacity-100" : "scale-100 opacity-75"
          }`}
        />
        <div
          className={`absolute inset-0 rounded-full border border-dashed ${s.ring} animate-orbit-spin`}
        />
        <div
          className={`absolute inset-1.5 rounded-full border ${s.ring} opacity-75 animate-orbit-spin-reverse`}
        />
        <div
          className={`relative rounded-full bg-[#060c18] border ${s.ring} flex items-center justify-center ${
            size === "sm" ? "w-6 h-6" : "w-10 h-10"
          }`}
        >
          <span
            className={`w-2.5 h-2.5 rounded-full ${s.dot} ${
              state !== "idle" ? "animate-ping" : "animate-pulse"
            }`}
          />
          <span className={`absolute w-2.5 h-2.5 rounded-full ${s.dot}`} />
        </div>
      </div>
      {size === "md" && (
        <span className="font-mono text-[10px] tracking-[0.24em] text-cyan-200/75">{s.label}</span>
      )}
    </div>
  );
}
