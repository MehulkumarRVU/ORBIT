import { useCallback, useEffect, useRef, useState } from "react";
import {
  finalTranscript,
  selectSpeechVoice,
  speechFailureMessage,
  speechLocale,
  speechSynthesisFailureMessage,
} from "./voiceCore";
import type { SpeechResultsLike } from "./voiceCore";

interface SpeechRecognitionEventLike {
  resultIndex?: number;
  results: SpeechResultsLike;
}
interface SpeechRecognitionLike {
  lang: string;
  interimResults: boolean;
  maxAlternatives: number;
  start: () => void;
  stop: () => void;
  abort?: () => void;
  onresult: ((e: SpeechRecognitionEventLike) => void) | null;
  onerror: ((e: { error?: string }) => void) | null;
  onend: (() => void) | null;
}

type SpeechCtor = new () => SpeechRecognitionLike;

function getSpeechCtor(): SpeechCtor | null {
  const w = window as unknown as {
    SpeechRecognition?: SpeechCtor;
    webkitSpeechRecognition?: SpeechCtor;
  };
  return w.SpeechRecognition ?? w.webkitSpeechRecognition ?? null;
}

export function useVoice(language: string, onTranscript: (text: string) => void) {
  const [listening, setListening] = useState(false);
  const [speaking, setSpeaking] = useState(false);
  const [autoSpeak, setAutoSpeak] = useState(false);
  const [speechError, setSpeechError] = useState("");
  const recognitionRef = useRef<SpeechRecognitionLike | null>(null);
  const utteranceRef = useRef<SpeechSynthesisUtterance | null>(null);
  const mountedRef = useRef(true);
  const sttSupported = Boolean(typeof window !== "undefined" && getSpeechCtor());
  const ttsSupported = Boolean(typeof window !== "undefined" && "speechSynthesis" in window);

  const locale = speechLocale(language);

  const cancelListening = useCallback(() => {
    const recognition = recognitionRef.current;
    recognitionRef.current = null;
    try {
      if (recognition?.abort) recognition.abort();
      else recognition?.stop();
    } catch {
      // The browser may already have ended the session; local state is still cancelled.
    }
    if (mountedRef.current) setListening(false);
  }, []);

  const stopSpeaking = useCallback(() => {
    if (ttsSupported) {
      window.speechSynthesis.cancel();
    }
    utteranceRef.current = null;
    if (mountedRef.current) setSpeaking(false);
  }, [ttsSupported]);

  const speak = useCallback(
    (text: string, languageOverride = language) => {
      if (!ttsSupported || !text.trim()) return;
      cancelListening();
      stopSpeaking();
      const utterance = new SpeechSynthesisUtterance(text.slice(0, 1200));
      const outputLocale = speechLocale(languageOverride);
      utteranceRef.current = utterance;
      utterance.lang = outputLocale;
      utterance.rate = 1.02;
      const availableVoices = window.speechSynthesis.getVoices();
      const selectedVoice = selectSpeechVoice(availableVoices, outputLocale);
      if (selectedVoice) utterance.voice = selectedVoice;
      else if (availableVoices.length > 0) {
        setSpeechError(`No installed ${outputLocale} voice was found; using the system speech fallback.`);
      }
      utterance.onstart = () => {
        if (mountedRef.current && utteranceRef.current === utterance) setSpeaking(true);
      };
      const finish = () => {
        if (mountedRef.current && utteranceRef.current === utterance) {
          utteranceRef.current = null;
          setSpeaking(false);
        }
      };
      utterance.onend = finish;
      utterance.onerror = (event) => {
        finish();
        const message = speechSynthesisFailureMessage(event.error);
        if (message) setSpeechError(message);
      };
      try {
        window.speechSynthesis.speak(utterance);
      } catch {
        utteranceRef.current = null;
        setSpeaking(false);
        setSpeechError("Speech output could not start. Check that a compatible system voice is available.");
      }
    },
    [cancelListening, language, stopSpeaking, ttsSupported]
  );

  const toggleListening = useCallback(() => {
    const activeRecognition = recognitionRef.current;
    if (activeRecognition) {
      try {
        activeRecognition.stop();
      } catch {
        recognitionRef.current = null;
        setListening(false);
        setSpeechError("The microphone session ended unexpectedly. Try again.");
      }
      return;
    }
    const Ctor = getSpeechCtor();
    if (!Ctor) return;
    stopSpeaking();
    setSpeechError("");
    const rec = new Ctor();
    rec.lang = locale;
    rec.interimResults = false;
    rec.maxAlternatives = 1;
    rec.onresult = (event) => {
      if (recognitionRef.current !== rec) return;
      const result = finalTranscript(event.results, event.resultIndex ?? 0);
      if (result) {
        setSpeechError("");
        onTranscript(result);
      }
    };
    rec.onerror = (event) => {
      if (recognitionRef.current !== rec) return;
      const message = speechFailureMessage(event.error ?? "unknown");
      if (message) setSpeechError(message);
    };
    rec.onend = () => {
      if (recognitionRef.current !== rec) return;
      recognitionRef.current = null;
      setListening(false);
    };
    recognitionRef.current = rec;
    setListening(true);
    try {
      rec.start();
    } catch {
      recognitionRef.current = null;
      setListening(false);
      setSpeechError("The microphone could not start. Check permission and try again.");
    }
  }, [locale, onTranscript, stopSpeaking]);

  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
      const recognition = recognitionRef.current;
      try {
        if (recognition?.abort) recognition.abort();
        else recognition?.stop();
      } catch {
        // The browser may have already ended the session during unmount.
      }
      recognitionRef.current = null;
      if (ttsSupported) window.speechSynthesis.cancel();
      utteranceRef.current = null;
    };
  }, [ttsSupported]);

  return {
    sttSupported,
    ttsSupported,
    listening,
    speaking,
    speechError,
    autoSpeak,
    setAutoSpeak,
    toggleListening,
    cancelListening,
    speak,
    stopSpeaking,
  };
}
