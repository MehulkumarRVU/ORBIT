import { describe, expect, it } from "vitest";
import {
  finalTranscript,
  selectSpeechVoice,
  speechFailureMessage,
  speechLocale,
  speechSynthesisFailureMessage,
} from "../hooks/voiceCore";

describe("voice core", () => {
  it("selects stable English and Hindi recognition locales, including Hinglish via English locale", () => {
    expect(speechLocale("en")).toBe("en-IN");
    expect(speechLocale("hi")).toBe("hi-IN");
    expect(speechLocale("hinglish")).toBe("en-IN");
  });

  it("returns only final recognition results from the event cursor onward", () => {
    const results = [
      Object.assign([{ transcript: "stale result" }], { isFinal: true }),
      Object.assign([{ transcript: "interim words" }], { isFinal: false }),
      Object.assign([{ transcript: "  open settings  " }], { isFinal: true }),
    ];
    expect(finalTranscript(results, 1)).toBe("open settings");
  });

  it("maps recoverable speech failures to safe, actionable messages", () => {
    expect(speechFailureMessage("not-allowed")).toContain("permission was denied");
    expect(speechFailureMessage("audio-capture")).toContain("No microphone is available");
    expect(speechFailureMessage("network")).toContain("speech service is unavailable");
    expect(speechFailureMessage("aborted")).toBeNull();
  });

  it("prefers an installed voice matching the response language and falls back by language", () => {
    const voices = [
      { lang: "en-US", localService: true },
      { lang: "hi-IN", localService: false },
      { lang: "hi-IN", localService: true },
    ];
    expect(selectSpeechVoice(voices, "hi-IN")).toBe(voices[2]);
    expect(selectSpeechVoice(voices, "en-IN")).toBe(voices[0]);
    expect(selectSpeechVoice([], "hi-IN")).toBeNull();
  });

  it("does not report user interruption as a TTS failure", () => {
    expect(speechSynthesisFailureMessage("interrupted")).toBeNull();
    expect(speechSynthesisFailureMessage("not-allowed")).toContain("blocked by the system");
  });
});
