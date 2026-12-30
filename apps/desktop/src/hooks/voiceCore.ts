export interface SpeechAlternativeLike {
  transcript: string;
}

export interface SpeechResultLike extends ArrayLike<SpeechAlternativeLike> {
  isFinal?: boolean;
}

export interface SpeechResultsLike extends ArrayLike<SpeechResultLike> {}

export type SpeechFailureCode =
  | "audio-capture"
  | "network"
  | "no-speech"
  | "permission-denied"
  | "service-unavailable"
  | "unknown";

export interface SpeechVoiceLike {
  lang: string;
  localService?: boolean;
}

export function speechLocale(language: string): string {
  if (language === "hi" || language === "hi-IN") return "hi-IN";
  return "en-IN";
}

export function selectSpeechVoice<T extends SpeechVoiceLike>(voices: readonly T[], locale: string): T | null {
  const normalizedLocale = locale.toLowerCase();
  const baseLanguage = normalizedLocale.split("-")[0];
  const matching = voices.filter((voice) => voice.lang.toLowerCase() === normalizedLocale);
  return (
    matching.find((voice) => voice.localService) ??
    matching[0] ??
    voices.find((voice) => voice.lang.toLowerCase().split("-")[0] === baseLanguage && voice.localService) ??
    voices.find((voice) => voice.lang.toLowerCase().split("-")[0] === baseLanguage) ??
    null
  );
}

export function speechSynthesisFailureMessage(code: string): string | null {
  if (code === "canceled" || code === "interrupted") return null;
  if (code === "not-allowed") return "Speech output was blocked by the system or WebView.";
  return "Speech output failed. The text response is still available in the conversation.";
}

export function finalTranscript(results: SpeechResultsLike, resultIndex = 0): string {
  const finalParts: string[] = [];
  for (let index = Math.max(0, resultIndex); index < results.length; index += 1) {
    const result = results[index];
    if (result?.isFinal === false) continue;
    const text = result?.[0]?.transcript?.trim();
    if (text) finalParts.push(text);
  }
  return finalParts.join(" ").trim();
}

export function speechFailureMessage(code: string): string | null {
  switch (code) {
    case "aborted":
      return null;
    case "audio-capture":
      return "No microphone is available. Check the selected input device and try again.";
    case "network":
      return "The browser speech service is unavailable. Check the connection or try again later.";
    case "no-speech":
      return "No speech was detected. Try again and speak after the microphone starts.";
    case "not-allowed":
    case "service-not-allowed":
      return "Microphone or speech permission was denied. Allow access in Windows and WebView settings.";
    default:
      return "Speech recognition stopped unexpectedly. Try again.";
  }
}
