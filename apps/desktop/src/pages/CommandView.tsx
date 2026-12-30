import { useCallback, useEffect, useRef, useState } from "react";
import {
  Mic,
  MicOff,
  Plus,
  Send,
  ShieldCheck,
  Square,
  Sparkles,
  Trash2,
  Volume2,
  VolumeX,
} from "lucide-react";
import { OrbitOrb } from "../components/OrbitOrb";
import { ScreenCaptureControl } from "../components/ScreenCaptureControl";
import { useVoice } from "../hooks/useVoice";
import { orbitApi } from "../services/api";
import type { ChatLanguage, ChatLanguagePreference, ConversationOut, HealthResponse, MessageOut, OrbState } from "../types/orbit";

interface CommandViewProps {
  health: HealthResponse | null;
  online: boolean;
}

const QUICK_PROMPTS = [
  "Analyze my current workspace and suggest improvements",
  "Draft a concise freelance outreach pitch for a React + AI automation project",
  "Plan my focused 4-hour deep work schedule for tomorrow",
  "मुझे आज के लिए एक product launch idea दो",
];

export function CommandView({ health, online }: CommandViewProps) {
  const [conversations, setConversations] = useState<ConversationOut[]>([]);
  const [activeId, setActiveId] = useState<string | null>(null);
  const [messages, setMessages] = useState<MessageOut[]>([]);
  const [input, setInput] = useState("");
  const [language, setLanguage] = useState<ChatLanguagePreference>("auto");
  const [responseLanguage, setResponseLanguage] = useState<ChatLanguage>("en");
  const [preference, setPreference] = useState("auto");
  const [privateMode, setPrivateMode] = useState(true);
  const [sending, setSending] = useState(false);
  const [error, setError] = useState("");
  const scrollRef = useRef<HTMLDivElement>(null);
  const chatRequestRef = useRef<AbortController | null>(null);

  const loadConversations = useCallback(async () => {
    try {
      const list = await orbitApi.listConversations();
      setConversations(list);
    } catch {
      // handled by parent connection badge
    }
  }, []);

  const selectConversation = useCallback(async (id: string) => {
    setActiveId(id);
    try {
      const detail = await orbitApi.getConversation(id);
      setMessages(detail.messages);
      if (detail.language === "en" || detail.language === "hi" || detail.language === "hinglish") {
        setResponseLanguage(detail.language);
      }
      if (detail.is_private) {
        setPrivateMode(true);
        setPreference("local");
      }
    } catch (err) {
      setError(String(err));
    }
  }, []);

  useEffect(() => {
    if (online) loadConversations();
  }, [online, loadConversations]);

  useEffect(() => {
    scrollRef.current?.scrollTo({ top: scrollRef.current.scrollHeight, behavior: "smooth" });
  }, [messages, sending]);

  useEffect(() => () => chatRequestRef.current?.abort(), []);

  const voice = useVoice(language, (transcript) => {
    setInput(transcript);
  });

  const sendMessage = useCallback(
    async (text: string) => {
      const trimmed = text.trim();
      if (!trimmed || sending) return;
      const controller = new AbortController();
      chatRequestRef.current = controller;
      setSending(true);
      setError("");
      setInput("");
      try {
        const res = await orbitApi.sendChat({
          message: trimmed,
          conversation_id: activeId,
          preference: privateMode ? "local" : preference,
          language,
          include_memory: true,
          is_private: privateMode,
        }, controller.signal);
        setActiveId(res.conversation_id);
        setResponseLanguage(res.language);
        if (res.is_private) {
          setPrivateMode(true);
          setPreference("local");
        }
        setMessages((prev) => [...prev, res.user_message, res.assistant_message]);
        loadConversations();
        if (voice.autoSpeak) {
          voice.speak(res.assistant_message.content, res.language);
        }
      } catch (err) {
        if (!(err instanceof DOMException && err.name === "AbortError")) {
          setError(`Could not reach ORBIT backend: ${err instanceof Error ? err.message : String(err)}`);
        }
      } finally {
        if (chatRequestRef.current === controller) {
          chatRequestRef.current = null;
          setSending(false);
        }
      }
    },
    [activeId, language, preference, privateMode, sending, loadConversations, voice.autoSpeak, voice.speak]
  );

  const cancelResponse = () => {
    chatRequestRef.current?.abort();
    chatRequestRef.current = null;
    setSending(false);
  };

  const orbState: OrbState = voice.listening
    ? "listening"
    : sending
    ? "thinking"
    : voice.speaking
    ? "speaking"
    : "idle";

  const handleNewChat = () => {
    setActiveId(null);
    setMessages([]);
    setResponseLanguage(language === "auto" ? "en" : language);
    setError("");
  };

  const handleDelete = async (id: string) => {
    await orbitApi.deleteConversation(id);
    if (activeId === id) handleNewChat();
    loadConversations();
  };

  return (
    <div className="flex h-full gap-4">
      {/* Conversation History Drawer */}
      <div className="hud-panel w-64 shrink-0 rounded-2xl p-3 flex flex-col">
        <button
          onClick={handleNewChat}
          className="w-full flex items-center justify-center gap-2 py-2.5 px-3 rounded-xl bg-cyan-500/15 hover:bg-cyan-500/25 border border-cyan-400/35 text-cyan-200 text-sm font-medium transition mb-3"
        >
          <Plus className="w-4 h-4" />
          New Session
        </button>

        <div className="flex-1 overflow-y-auto space-y-1.5 pr-1">
          {conversations.length === 0 ? (
            <p className="text-xs text-slate-500 text-center py-8">
              No saved sessions yet. Start talking or type below.
            </p>
          ) : (
            conversations.map((conv) => (
              <div
                key={conv.id}
                onClick={() => selectConversation(conv.id)}
                className={`group flex items-center justify-between gap-2 px-3 py-2 rounded-xl cursor-pointer transition text-xs ${
                  activeId === conv.id
                    ? "bg-cyan-500/15 text-cyan-100 border border-cyan-400/30"
                    : "text-slate-400 hover:bg-white/5 hover:text-slate-200 border border-transparent"
                }`}
              >
                <div className="min-w-0">
                  <p className="truncate font-medium">{conv.title}</p>
                  <p className="text-[10px] text-slate-500 font-mono">
                    {conv.message_count} msg · {conv.language.toUpperCase()}{conv.is_private ? " · PRIVATE" : ""}
                  </p>
                </div>
                <button
                  onClick={(e) => {
                    e.stopPropagation();
                    handleDelete(conv.id);
                  }}
                  className="opacity-0 group-hover:opacity-100 text-slate-500 hover:text-rose-400 transition"
                  title="Delete conversation"
                >
                  <Trash2 className="w-3.5 h-3.5" />
                </button>
              </div>
            ))
          )}
        </div>
      </div>

      {/* Main Command Stage */}
      <div className="hud-panel flex-1 rounded-2xl flex flex-col overflow-hidden">
        {/* Top Control Bar */}
        <div className="flex flex-wrap items-center justify-between gap-3 px-5 py-3.5 border-b border-cyan-500/15">
          <div className="flex items-center gap-3">
            <OrbitOrb state={orbState} size="sm" />
            <div>
              <h2 className="text-sm font-semibold text-slate-100 tracking-wide">Command Center</h2>
              <p className="text-[11px] font-mono text-slate-400">
                {health?.ollama_available
                  ? `LOCAL MODEL: ${health.ollama_models[0] ?? "ollama"}`
                  : "LOCAL AI STANDBY (start Ollama for live inference)"}
              </p>
            </div>
          </div>

          <div className="flex items-center gap-2 text-xs">
            <select
              value={language}
              onChange={(e) => setLanguage(e.target.value as ChatLanguagePreference)}
              className="hud-card rounded-lg px-2.5 py-1.5 text-slate-200 outline-none focus:border-cyan-400/50"
            >
              <option value="auto">Auto detect</option>
              <option value="en">English</option>
              <option value="hi">हिंदी (Hindi)</option>
              <option value="hinglish">Hinglish</option>
            </select>

            <select
              value={preference}
              onChange={(e) => setPreference(e.target.value)}
              className="hud-card rounded-lg px-2.5 py-1.5 text-slate-200 outline-none focus:border-cyan-400/50"
            >
              <option value="local">Local Only</option>
              <option value="auto">Hybrid Auto</option>
              <option value="cloud">Cloud Prefer</option>
            </select>

            <button
              onClick={() => {
                const nextPrivate = !privateMode;
                setPrivateMode(nextPrivate);
                if (nextPrivate) setPreference("local");
              }}
              className={`flex items-center gap-1.5 px-2.5 py-1.5 rounded-lg border transition ${
                privateMode
                  ? "bg-emerald-500/15 border-emerald-400/35 text-emerald-300"
                  : "bg-white/5 border-white/10 text-slate-400"
              }`}
              title="Keep request strictly local"
            >
              <ShieldCheck className="w-3.5 h-3.5" />
              {privateMode ? "Private" : "Standard"}
            </button>

            <button
              onClick={() => {
                if (voice.speaking) voice.stopSpeaking();
                voice.setAutoSpeak((v) => !v);
              }}
              className={`p-1.5 rounded-lg border transition ${
                voice.autoSpeak
                  ? "bg-cyan-500/20 border-cyan-400/40 text-cyan-200"
                  : "bg-white/5 border-white/10 text-slate-400"
              }`}
              title={voice.autoSpeak ? "Voice reply enabled" : "Enable voice reply"}
            >
              {voice.autoSpeak ? <Volume2 className="w-4 h-4" /> : <VolumeX className="w-4 h-4" />}
            </button>
          </div>
        </div>

        <ScreenCaptureControl />

        {/* Messages Area */}
        <div ref={scrollRef} className="flex-1 overflow-y-auto px-6 py-5 space-y-4 hud-grid">
          {messages.length === 0 ? (
            <div className="h-full flex flex-col items-center justify-center text-center max-w-xl mx-auto">
              <OrbitOrb state={orbState} size="md" />
              <h3 className="mt-4 text-xl font-semibold text-slate-100">
                Ready for your command.
              </h3>
              <p className="mt-1.5 text-sm text-slate-400">
                Speak or type naturally in English, Hindi, or Hinglish. ORBIT routes locally first
                and remembers what matters in your private SQLite vault.
              </p>

              <div className="grid grid-cols-1 sm:grid-cols-2 gap-2.5 mt-6 w-full">
                {QUICK_PROMPTS.map((prompt) => (
                  <button
                    key={prompt}
                    onClick={() => sendMessage(prompt)}
                    className="hud-card hover:border-cyan-400/45 text-left px-3.5 py-2.5 rounded-xl text-xs text-slate-300 hover:text-cyan-100 transition flex items-start gap-2"
                  >
                    <Sparkles className="w-3.5 h-3.5 text-cyan-400 shrink-0 mt-0.5" />
                    <span>{prompt}</span>
                  </button>
                ))}
              </div>
            </div>
          ) : (
            messages.map((msg) => {
              const isUser = msg.role === "user";
              return (
                <div key={msg.id} className={`flex ${isUser ? "justify-end" : "justify-start"}`}>
                  <div
                    className={`max-w-[78%] rounded-2xl px-4 py-3 text-sm leading-relaxed whitespace-pre-wrap ${
                      isUser
                        ? "bg-cyan-500/20 border border-cyan-400/35 text-cyan-50"
                        : "hud-card text-slate-100"
                    }`}
                  >
                    <p>{msg.content}</p>
                    <div className="mt-2 flex items-center justify-between gap-4 text-[10px] font-mono text-slate-400">
                      <span>
                        {isUser
                          ? "YOU"
                          : `${msg.provider.toUpperCase()}${msg.model ? ` · ${msg.model}` : ""}`}
                      </span>
                      <div className="flex items-center gap-2">
                        {!isUser && msg.latency_ms > 0 && <span>{msg.latency_ms}ms</span>}
                        {!isUser && voice.ttsSupported && (
                          <button
                            onClick={() => voice.speak(msg.content, responseLanguage)}
                            className="hover:text-cyan-300 transition"
                            title="Speak message"
                          >
                            <Volume2 className="w-3 h-3" />
                          </button>
                        )}
                      </div>
                    </div>
                  </div>
                </div>
              );
            })
          )}

          {sending && (
            <div className="flex justify-start">
              <div className="hud-card rounded-2xl px-4 py-3 text-xs font-mono text-cyan-300 animate-pulse">
                ORBIT is thinking locally...
              </div>
            </div>
          )}

          {error && (
            <div className="rounded-xl border border-rose-500/40 bg-rose-500/10 px-4 py-2.5 text-xs text-rose-200">
              {error}
            </div>
          )}
          {voice.speechError && (
            <div role="status" className="rounded-xl border border-amber-400/40 bg-amber-500/10 px-4 py-2.5 text-xs text-amber-200">
              {voice.speechError}
            </div>
          )}
        </div>

        {/* Input Composer */}
        <form
          onSubmit={(e) => {
            e.preventDefault();
            sendMessage(input);
          }}
          className="px-5 py-4 border-t border-cyan-500/15 flex items-center gap-2.5"
        >
          <button
            type="button"
            onClick={voice.toggleListening}
            disabled={!voice.sttSupported}
            title={voice.sttSupported
              ? "Toggle voice input. Browser speech recognition may process audio outside ORBIT."
              : "Speech recognition unavailable in this WebView"}
            className={`p-3 rounded-xl border transition ${
              voice.listening
                ? "bg-emerald-500/25 border-emerald-400 text-emerald-200 animate-pulse"
                : "hud-card text-cyan-300 hover:border-cyan-400/45 disabled:opacity-40"
            }`}
          >
            {voice.listening ? <MicOff className="w-4 h-4" /> : <Mic className="w-4 h-4" />}
          </button>

          <input
            value={input}
            onChange={(e) => setInput(e.target.value)}
            placeholder={
              voice.listening
                ? "Listening... speak clearly"
                : "Ask ORBIT anything, or give a command..."
            }
            className="flex-1 hud-card rounded-xl px-4 py-3 text-sm text-slate-100 placeholder:text-slate-500 outline-none focus:border-cyan-400/55"
          />

          {sending && (
            <button
              type="button"
              onClick={cancelResponse}
              className="p-3 rounded-xl border border-rose-400/40 bg-rose-500/10 text-rose-200 hover:bg-rose-500/20"
              title="Cancel the current ORBIT response"
              aria-label="Cancel response"
            >
              <Square className="w-4 h-4" />
            </button>
          )}

          <button
            type="submit"
            disabled={!input.trim() || sending}
            className="px-4 py-3 rounded-xl bg-cyan-500/25 hover:bg-cyan-500/35 border border-cyan-400/50 text-cyan-100 font-medium text-sm flex items-center gap-2 transition disabled:opacity-40"
          >
            <Send className="w-4 h-4" />
            Send
          </button>
        </form>
        <p className="px-5 pb-2 text-[10px] text-slate-500">
          Speech recognition is browser-managed and may process audio outside ORBIT. Its language accuracy is unverified; Auto applies to text chat detection. ORBIT receives only the transcript, and AI routing follows the selected privacy mode.
        </p>
      </div>
    </div>
  );
}
