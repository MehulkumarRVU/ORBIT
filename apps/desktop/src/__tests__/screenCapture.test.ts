import { describe, expect, it, vi } from "vitest";
import {
  captureAndSendOneFrame,
  type CaptureStream,
  type ScreenCapturePlatform,
  type ScreenCaptureReceipt,
} from "../services/screenCapture";

const receipt: ScreenCaptureReceipt = {
  accepted: true,
  stored: false,
  width: 640,
  height: 480,
  bytes_received: 100,
  note: "discarded",
};

function setup() {
  const stop = vi.fn();
  const stream: CaptureStream = { getTracks: () => [{ stop }] };
  const requestDisplayMedia = vi.fn(async () => stream);
  const captureOneFrame = vi.fn(async () => new Blob(["frame"], { type: "image/jpeg" }));
  const platform: ScreenCapturePlatform = { requestDisplayMedia, captureOneFrame };
  return { stop, stream, requestDisplayMedia, captureOneFrame, platform };
}

describe("one-shot screen capture lifecycle", () => {
  it("requests the picker, captures one frame, uploads once, and stops the stream", async () => {
    const { stop, requestDisplayMedia, captureOneFrame, platform } = setup();
    const upload = vi.fn(async () => receipt);
    const phases: string[] = [];
    const result = await captureAndSendOneFrame(platform, upload, new AbortController().signal, (phase) => phases.push(phase));

    expect(requestDisplayMedia).toHaveBeenCalledTimes(1);
    expect(captureOneFrame).toHaveBeenCalledTimes(1);
    expect(upload).toHaveBeenCalledTimes(1);
    expect(stop).toHaveBeenCalled();
    expect(result.stored).toBe(false);
    expect(phases).toEqual(["selecting", "capturing", "sending"]);
  });

  it("stops the selected stream and does not upload when cancelled after selection", async () => {
    const { stop, captureOneFrame, platform } = setup();
    const controller = new AbortController();
    const upload = vi.fn(async () => receipt);
    captureOneFrame.mockImplementation(async () => {
      controller.abort();
      return new Blob(["frame"], { type: "image/jpeg" });
    });

    await expect(captureAndSendOneFrame(platform, upload, controller.signal, vi.fn())).rejects.toMatchObject({ name: "AbortError" });
    expect(upload).not.toHaveBeenCalled();
    expect(stop).toHaveBeenCalled();
  });

  it("stops tracks after frame or upload failures", async () => {
    const frameFailure = setup();
    frameFailure.captureOneFrame.mockRejectedValue(new Error("frame failed"));
    await expect(captureAndSendOneFrame(frameFailure.platform, vi.fn(), new AbortController().signal, vi.fn())).rejects.toThrow("frame failed");
    expect(frameFailure.stop).toHaveBeenCalled();

    const uploadFailure = setup();
    const abortableUpload = vi.fn(async (_image: Blob, signal: AbortSignal) => {
      signal.throwIfAborted();
      throw new DOMException("cancelled", "AbortError");
    });
    await expect(captureAndSendOneFrame(uploadFailure.platform, abortableUpload, new AbortController().signal, vi.fn())).rejects.toMatchObject({ name: "AbortError" });
    expect(uploadFailure.stop).toHaveBeenCalled();
  });

  it("does not open a picker when already cancelled", async () => {
    const { requestDisplayMedia, platform } = setup();
    const controller = new AbortController();
    controller.abort();
    await expect(captureAndSendOneFrame(platform, vi.fn(), controller.signal, vi.fn())).rejects.toMatchObject({ name: "AbortError" });
    expect(requestDisplayMedia).not.toHaveBeenCalled();
  });
});
