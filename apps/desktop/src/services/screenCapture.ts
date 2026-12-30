export interface ScreenCaptureReceipt {
  accepted: boolean;
  stored: false;
  width: number;
  height: number;
  bytes_received: number;
  note: string;
}

export type CapturePhase = "selecting" | "capturing" | "sending";

export interface CaptureTrack {
  stop(): void;
}

export interface CaptureStream {
  getTracks(): CaptureTrack[];
}

export interface ScreenCapturePlatform {
  requestDisplayMedia(): Promise<CaptureStream>;
  captureOneFrame(stream: CaptureStream, signal: AbortSignal): Promise<Blob>;
}

function throwIfAborted(signal: AbortSignal): void {
  if (signal.aborted) throw new DOMException("Screen capture was cancelled.", "AbortError");
}

function stopTracks(stream: CaptureStream | null): void {
  for (const track of stream?.getTracks() ?? []) {
    try {
      track.stop();
    } catch {
      // Cleanup continues for all tracks even if one WebView track throws.
    }
  }
}

export async function captureAndSendOneFrame(
  platform: ScreenCapturePlatform,
  upload: (image: Blob, signal: AbortSignal) => Promise<ScreenCaptureReceipt>,
  signal: AbortSignal,
  onPhase: (phase: CapturePhase) => void
): Promise<ScreenCaptureReceipt> {
  let stream: CaptureStream | null = null;
  let image: Blob | null = null;
  try {
    throwIfAborted(signal);
    onPhase("selecting");
    // The platform picker is requested before the first await, preserving the
    // transient user activation from the button click.
    const streamPromise = platform.requestDisplayMedia();
    stream = await streamPromise;
    throwIfAborted(signal);
    onPhase("capturing");
    image = await platform.captureOneFrame(stream, signal);
    stopTracks(stream);
    throwIfAborted(signal);
    onPhase("sending");
    return await upload(image, signal);
  } finally {
    stopTracks(stream);
    image = null;
    stream = null;
  }
}

function waitForFrame(video: HTMLVideoElement, signal: AbortSignal): Promise<void> {
  if (video.readyState >= HTMLMediaElement.HAVE_CURRENT_DATA) return Promise.resolve();
  return new Promise((resolve, reject) => {
    const timeout = window.setTimeout(() => finish(new Error("The selected surface did not provide a frame.")), 10_000);
    const finish = (error?: Error) => {
      window.clearTimeout(timeout);
      video.removeEventListener("loadeddata", onLoaded);
      signal.removeEventListener("abort", onAbort);
      if (error) reject(error);
      else resolve();
    };
    const onLoaded = () => finish();
    const onAbort = () => finish(new DOMException("Screen capture was cancelled.", "AbortError"));
    video.addEventListener("loadeddata", onLoaded, { once: true });
    signal.addEventListener("abort", onAbort, { once: true });
    if (signal.aborted) onAbort();
  });
}

async function playWithCancellation(video: HTMLVideoElement, signal: AbortSignal): Promise<void> {
  let abortHandler: (() => void) | null = null;
  const aborted = new Promise<never>((_resolve, reject) => {
    abortHandler = () => reject(new DOMException("Screen capture was cancelled.", "AbortError"));
    if (signal.aborted) abortHandler();
    else signal.addEventListener("abort", abortHandler, { once: true });
  });
  try {
    await Promise.race([video.play(), aborted]);
  } finally {
    if (abortHandler) signal.removeEventListener("abort", abortHandler);
  }
}

export const webScreenCapturePlatform: ScreenCapturePlatform = {
  requestDisplayMedia() {
    const mediaDevices = navigator.mediaDevices;
    if (typeof mediaDevices?.getDisplayMedia !== "function") {
      throw new Error("This WebView does not support the operating-system screen picker.");
    }
    // Called directly from the user click path. No app-controlled source is selected.
    return mediaDevices.getDisplayMedia({ video: true, audio: false });
  },

  async captureOneFrame(stream, signal) {
    const nativeStream = stream as MediaStream;
    const video = document.createElement("video");
    video.muted = true;
    video.playsInline = true;
    video.srcObject = nativeStream;
    const canvas = document.createElement("canvas");
    try {
      await playWithCancellation(video, signal);
      await waitForFrame(video, signal);
      throwIfAborted(signal);
      const sourceWidth = video.videoWidth;
      const sourceHeight = video.videoHeight;
      if (sourceWidth < 1 || sourceHeight < 1) throw new Error("The selected surface has no readable frame.");
      const scale = Math.min(1, 1920 / sourceWidth, 1080 / sourceHeight);
      canvas.width = Math.max(1, Math.floor(sourceWidth * scale));
      canvas.height = Math.max(1, Math.floor(sourceHeight * scale));
      const context = canvas.getContext("2d", { alpha: false });
      if (!context) throw new Error("This WebView cannot create a temporary capture buffer.");
      context.drawImage(video, 0, 0, canvas.width, canvas.height);
      const blob = await new Promise<Blob>((resolve, reject) => {
        canvas.toBlob(
          (value) => value ? resolve(value) : reject(new Error("The selected frame could not be encoded.")),
          "image/jpeg",
          0.78
        );
      });
      if (blob.size > 2 * 1024 * 1024) throw new Error("The selected frame exceeds ORBIT’s 2 MiB capture limit.");
      throwIfAborted(signal);
      return blob;
    } finally {
      video.pause();
      video.srcObject = null;
      canvas.width = 0;
      canvas.height = 0;
    }
  },
};
