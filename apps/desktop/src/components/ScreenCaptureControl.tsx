import { useEffect, useRef, useState } from "react";
import { LoaderCircle, MonitorUp, X } from "lucide-react";
import { orbitApi } from "../services/api";
import {
  captureAndSendOneFrame,
  webScreenCapturePlatform,
  type CapturePhase,
} from "../services/screenCapture";

const PHASE_TEXT: Record<CapturePhase, string> = {
  selecting: "Choose a screen or window in the system picker…",
  capturing: "Capturing one frame…",
  sending: "Sending the frame to the local ORBIT backend…",
};

export function ScreenCaptureControl() {
  const [phase, setPhase] = useState<CapturePhase | null>(null);
  const [message, setMessage] = useState("");
  const [cancelling, setCancelling] = useState(false);
  const requestRef = useRef<AbortController | null>(null);

  useEffect(() => () => requestRef.current?.abort(), []);

  const startCapture = () => {
    if (requestRef.current) return;
    const controller = new AbortController();
    requestRef.current = controller;
    setMessage("");
    setCancelling(false);
    setPhase("selecting");
    void captureAndSendOneFrame(
      webScreenCapturePlatform,
      (image, signal) => orbitApi.captureScreen(image, signal),
      controller.signal,
      setPhase
    ).then(() => {
      setMessage("One frame was validated by the local backend and discarded. No image analysis was performed.");
    }).catch((error: unknown) => {
      if (error instanceof DOMException && error.name === "AbortError") {
        setMessage("Capture cancelled; temporary capture data was cleared.");
      } else {
        const detail = error instanceof Error ? error.message : "The one-shot capture failed.";
        setMessage(detail);
      }
    }).finally(() => {
      if (requestRef.current === controller) requestRef.current = null;
      setPhase(null);
      setCancelling(false);
    });
  };

  const cancelCapture = () => {
    setCancelling(true);
    requestRef.current?.abort();
    if (phase === "selecting") {
      setMessage("Cancel requested. If the system picker is open, close it to finish cancelling.");
    }
  };

  return (
    <section className="border-b border-cyan-500/15 bg-slate-950/35 px-5 py-3" aria-label="One-shot screen capture">
      <div className="flex flex-wrap items-center gap-3">
        <button
          type="button"
          onClick={startCapture}
          disabled={phase !== null}
          className="inline-flex items-center gap-2 rounded-lg border border-cyan-400/35 bg-cyan-500/10 px-3 py-2 text-xs font-medium text-cyan-100 transition hover:bg-cyan-500/20 disabled:opacity-50"
        >
          <MonitorUp className="h-4 w-4" />
          Capture Screen
        </button>
        {phase && (
          <div role="status" aria-live="polite" className="flex items-center gap-2 text-xs text-cyan-200">
            <LoaderCircle className="h-3.5 w-3.5 animate-spin" />
            <span>{cancelling ? "Cancelling capture…" : PHASE_TEXT[phase]}</span>
          </div>
        )}
        {phase && (
          <button
            type="button"
            onClick={cancelCapture}
            disabled={cancelling}
            className="inline-flex items-center gap-1.5 rounded-lg border border-rose-400/35 px-2.5 py-1.5 text-xs text-rose-200 hover:bg-rose-500/10 disabled:opacity-50"
          >
            <X className="h-3.5 w-3.5" /> Cancel
          </button>
        )}
        {message && <p role="status" aria-live="polite" className="min-w-0 flex-1 text-xs text-slate-300">{message}</p>}
      </div>
      <p className="mt-2 text-[10px] leading-relaxed text-slate-500">
        ORBIT asks the system picker for one screen or window and sends one resized JPEG only to this local backend for validation. The image is discarded without analysis, saved history, memory, cloud transfer, or desktop actions. The operating system may keep its picker open until you choose or close it.
      </p>
    </section>
  );
}
