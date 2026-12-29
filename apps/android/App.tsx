import React, { useState } from "react";
import {
  SafeAreaView,
  ScrollView,
  StyleSheet,
  Text,
  TextInput,
  TouchableOpacity,
  View,
} from "react-native";

const DEFAULT_API = "http://10.0.2.2:8000/api/v1";

export default function App() {
  const [apiBase, setApiBase] = useState(DEFAULT_API);
  const [pairingCode, setPairingCode] = useState("");
  const [message, setMessage] = useState("");
  const [replies, setReplies] = useState<Array<{ role: string; text: string }>>([]);
  const [status, setStatus] = useState("Ready to connect to ORBIT Desktop Core");

  const sendMessage = async () => {
    const trimmed = message.trim();
    if (!trimmed) return;
    setMessage("");
    setReplies((prev) => [...prev, { role: "you", text: trimmed }]);
    try {
      const res = await fetch(`${apiBase}/chat`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ message: trimmed, preference: "auto", language: "en" }),
      });
      const data = await res.json();
      setReplies((prev) => [
        ...prev,
        { role: "orbit", text: data?.assistant_message?.content ?? "No reply received." },
      ]);
      setStatus(`Connected · ${data?.provider_used ?? "local"}`);
    } catch (err) {
      setStatus(`Connection failed: ${String(err)}`);
    }
  };

  return (
    <SafeAreaView style={styles.root}>
      <View style={styles.header}>
        <Text style={styles.brand}>ORBIT MOBILE</Text>
        <Text style={styles.sub}>{status}</Text>
      </View>

      <View style={styles.card}>
        <TextInput
          style={styles.input}
          value={apiBase}
          onChangeText={setApiBase}
          placeholder="Desktop API URL"
          placeholderTextColor="#64748b"
        />
        <TextInput
          style={[styles.input, { marginTop: 8 }]}
          value={pairingCode}
          onChangeText={setPairingCode}
          placeholder="Pairing Code (e.g. ORB-123456)"
          placeholderTextColor="#64748b"
        />
      </View>

      <ScrollView style={styles.feed}>
        {replies.map((item, idx) => (
          <View
            key={idx}
            style={[styles.bubble, item.role === "you" ? styles.userBubble : styles.orbitBubble]}
          >
            <Text style={styles.bubbleRole}>{item.role.toUpperCase()}</Text>
            <Text style={styles.bubbleText}>{item.text}</Text>
          </View>
        ))}
      </ScrollView>

      <View style={styles.composer}>
        <TextInput
          style={[styles.input, { flex: 1 }]}
          value={message}
          onChangeText={setMessage}
          placeholder="Talk to ORBIT..."
          placeholderTextColor="#64748b"
        />
        <TouchableOpacity style={styles.sendBtn} onPress={sendMessage}>
          <Text style={styles.sendText}>Send</Text>
        </TouchableOpacity>
      </View>
    </SafeAreaView>
  );
}

const styles = StyleSheet.create({
  root: { flex: 1, backgroundColor: "#050a14", padding: 16 },
  header: { marginBottom: 12 },
  brand: { color: "#22d3ee", fontSize: 18, fontWeight: "700", letterSpacing: 3 },
  sub: { color: "#94a3b8", fontSize: 12, marginTop: 4 },
  card: {
    backgroundColor: "#0b1324",
    borderColor: "rgba(56,189,248,0.2)",
    borderWidth: 1,
    borderRadius: 12,
    padding: 12,
    marginBottom: 12,
  },
  input: {
    backgroundColor: "#0f1a30",
    color: "#f1f5f9",
    borderRadius: 10,
    paddingHorizontal: 12,
    paddingVertical: 10,
    borderWidth: 1,
    borderColor: "rgba(56,189,248,0.18)",
  },
  feed: { flex: 1, marginBottom: 12 },
  bubble: { borderRadius: 12, padding: 12, marginBottom: 8 },
  userBubble: { backgroundColor: "rgba(34,211,238,0.18)", alignSelf: "flex-end", maxWidth: "85%" },
  orbitBubble: { backgroundColor: "#0f1a30", alignSelf: "flex-start", maxWidth: "85%" },
  bubbleRole: { color: "#38bdf8", fontSize: 10, marginBottom: 4, fontWeight: "600" },
  bubbleText: { color: "#e2e8f0", fontSize: 14 },
  composer: { flexDirection: "row", gap: 8, alignItems: "center" },
  sendBtn: {
    backgroundColor: "#0891b2",
    paddingHorizontal: 16,
    paddingVertical: 12,
    borderRadius: 10,
  },
  sendText: { color: "#ffffff", fontWeight: "600" },
});
