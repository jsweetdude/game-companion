/* Asking: type in the chat drawer, or hold Space (or the talk button) and speak.
   Short answers are spoken with the Mac's own voices; detail stays in the drawer. */

let CHAT = [];

const Talk = {
  listeners: new Set(),
  speak: true,
  voice: null,
  speakId: null,   // only the answer to the latest spoken question is voiced
  notes: [],
  seen: new Set(),
  emit() { for (const f of this.listeners) f(); },
  onMessage(m) {
    if (m.type === "chat") { CHAT = m.chat; this.emit(); return; }
    if (m.type === "sentence") {
      const t = CHAT.find(x => x.id === m.id);
      if (t) { t.spoken = (t.spoken ? t.spoken + " " : "") + m.sentence; t.state = "answering"; }
      if (this.speak && m.speak && (m.id === this.speakId || m.unprompted) && !Mic.rec) this.say(m.sentence);
      this.emit();
      return;
    }
    if (m.type === "answer") {
      const i = CHAT.findIndex(x => x.id === m.turn.id);
      if (i >= 0) CHAT[i] = m.turn; else CHAT.push(m.turn);
      this.emit();
    }
  },
  pickVoice() {
    if (this.voice || !window.speechSynthesis) return this.voice;
    const vs = speechSynthesis.getVoices().filter(v => v.lang && v.lang.startsWith("en") && v.localService);
    this.voice = vs.find(v => /Samantha|Ava|Zoe|Allison/.test(v.name)) || vs[0] || null;
    return this.voice;
  },
  say(text) {
    if (!window.speechSynthesis) return;
    const u = new SpeechSynthesisUtterance(text);
    const v = this.pickVoice();
    if (v) u.voice = v;
    u.rate = 1.05;
    speechSynthesis.speak(u);
  },
  hush() { if (window.speechSynthesis) speechSynthesis.cancel(); }
};

function useTalk() {
  const [, setN] = useState(0);
  useEffect(() => {
    const f = () => setN(n => n + 1);
    Talk.listeners.add(f);
    return () => Talk.listeners.delete(f);
  }, []);
  return CHAT;
}

function note(text) {
  CHAT.push({ id: "note-" + Date.now(), q: "", spoken: "", error: text, state: "done" });
  Talk.emit();
}

async function askText(text) {
  Talk.hush();
  Talk.speakId = null;
  try {
    const r = await postJSON("/api/ask", { text });
    if (!r.ok) { note(r.status === 429 ? "Still answering the last questions. Try again in a moment." : "Couldn't send that question."); return false; }
    return true;
  } catch (e) { note("The companion isn't answering. Is it still running?"); return false; }
}

/* Recording: MediaRecorder from the laptop microphone while the key or button is held.
   The hold is tracked across the permission prompt, and the microphone is released after each question. */
const Mic = {
  rec: null, chunks: [], stream: null, busy: false, holding: false,
  async start() {
    if (this.rec || this.busy || this.holding) return false;
    this.holding = true;
    Talk.hush();
    Talk.speakId = null;
    let stream;
    try {
      stream = await navigator.mediaDevices.getUserMedia({ audio: { echoCancellation: true, noiseSuppression: true } });
    } catch (e) { this.holding = false; note("Allow the microphone for this page to ask out loud."); return false; }
    if (!this.holding) { stream.getTracks().forEach(t => t.stop()); return false; }  // let go during the prompt
    this.stream = stream;
    this.chunks = [];
    this.rec = new MediaRecorder(stream);
    this.rec.ondataavailable = e => { if (e.data.size) this.chunks.push(e.data); };
    this.rec.start();
    Talk.emit();
    return true;
  },
  async stop() {
    this.holding = false;
    if (!this.rec) return;
    const rec = this.rec;
    this.rec = null;
    this.busy = true;
    Talk.emit();
    const done = new Promise(res => { rec.onstop = res; });
    rec.stop();
    await done;
    if (this.stream) { this.stream.getTracks().forEach(t => t.stop()); this.stream = null; }
    const blob = new Blob(this.chunks, { type: rec.mimeType || "audio/webm" });
    try {
      if (blob.size < 2000) return;
      const r = await fetch("/api/ask/audio", { method: "POST", headers: { "Content-Type": blob.type }, body: blob });
      if (!r.ok) { note(r.status === 503 ? "Speech is off right now; type the question instead." : r.status === 429 ? "Still working on the last question." : "Couldn't send that recording."); return; }
      const j = await r.json();
      if (!j.heard) note("Didn't catch that. Hold Space while you speak.");
      else Talk.speakId = j.id;
    } catch (e) { note("The companion isn't answering. Is it still running?"); }
    finally { this.busy = false; Talk.emit(); }
  }
};

function useHoldToTalk(enabled) {
  useEffect(() => {
    if (!enabled) return;
    const typing = e => /INPUT|TEXTAREA/.test((e.target && e.target.tagName) || "") || (e.target && e.target.isContentEditable);
    const down = e => { if (e.code === "Space" && !e.repeat && !typing(e)) { e.preventDefault(); Mic.start(); } };
    const up = e => { if (e.code === "Space" && !typing(e)) { e.preventDefault(); Mic.stop(); } };
    const lost = () => { if (Mic.holding || Mic.rec) Mic.stop(); };  // a missed key-up never leaves the mic open
    window.addEventListener("keydown", down);
    window.addEventListener("keyup", up);
    window.addEventListener("blur", lost);
    return () => { window.removeEventListener("keydown", down); window.removeEventListener("keyup", up); window.removeEventListener("blur", lost); lost(); };
  }, [enabled]);
}

function TalkButton() {
  const chat = useTalk();
  const listening = !!Mic.rec, thinking = Mic.busy || chat.some(t => t.state === "thinking");
  const label = listening ? "Listening…" : thinking ? "Thinking…" : "Hold to talk";
  return html`
    <${Button} size="compact-sm" color=${listening ? "red" : "blue"}
      leftSection=${html`<${Icon} name=${listening ? "microphone-filled" : "microphone"} size=${15} />`}
      rightSection=${html`<${Kbd} size="xs">Space</${Kbd}>`}
      onMouseDown=${() => Mic.start()} onMouseUp=${() => Mic.stop()} onMouseLeave=${() => Mic.rec && Mic.stop()}>${label}</${Button}>`;
}

function ChatButton({ onOpen }) {
  const chat = useTalk();
  const last = chat[chat.length - 1];
  const unread = !!(last && last.detail && !Talk.seen.has(last.id));
  return html`
    <${Tooltip} label="Conversation and typed questions (/)" withArrow>
      <${ActionIcon} variant=${unread ? "filled" : "default"} color=${unread ? "blue" : "gray"} size="md" onClick=${onOpen} aria-label="Open the conversation">
        <${Icon} name="message-2" size=${16} />
      </${ActionIcon}>
    </${Tooltip}>`;
}

function ChatDrawer({ opened, onClose }) {
  const chat = useTalk();
  if (opened) for (const t of chat) Talk.seen.add(t.id);
  const [text, setText] = useState("");
  const [speak, setSpeak] = useState(Talk.speak);
  const end = useRef(null);
  useEffect(() => { if (end.current) end.current.scrollIntoView({ block: "end" }); }, [chat.length, opened, chat.length && chat[chat.length - 1].spoken]);
  const send = () => { const t = text.trim(); if (!t) return; askText(t).then(ok => { if (ok) setText(""); }); };
  const detailLines = d => d.split("\n").map(s => s.trim()).filter(Boolean);
  return html`
    <${Drawer} opened=${opened} onClose=${onClose} position="right" size=${420} title="Ask the companion" overlayProps=${{ backgroundOpacity: 0.25 }}>
      <div style=${{ display: "flex", flexDirection: "column", gap: 12, height: "calc(100vh - 110px)" }}>
        <${Switch} size="xs" label="Speak answers" checked=${speak} onChange=${e => { Talk.speak = e.currentTarget.checked; setSpeak(Talk.speak); if (!Talk.speak) Talk.hush(); }} />
        <${ScrollArea} style=${{ flex: 1 }} type="auto" offsetScrollbars>
          ${chat.length === 0 ? html`<${Text} size="sm" c="dimmed">Ask what to do next, how to get somewhere, or about what's on screen. Hold Space to speak.</${Text}>` : null}
          ${chat.map(t => html`
            <div key=${t.id} style=${{ marginBottom: 14 }}>
              ${t.q ? html`<${Text} size="sm" fw=${600} c="blue.3">${t.q}</${Text}>` : t.source === "companion" ? html`<${Text} size="xs" c="dimmed">Companion</${Text}>` : null}
              ${t.state === "thinking" && !t.spoken ? html`<${Text} size="sm" c="dimmed">Thinking…</${Text}>` : null}
              ${t.spoken ? html`<${Text} size="sm" mt=${4}>${t.spoken}</${Text}>` : null}
              ${t.detail ? html`<div style=${{ marginTop: 6 }}>${detailLines(t.detail).map((l, i) => html`<${Text} key=${i} size="sm" c="dimmed">${l}</${Text}>`)}</div>` : null}
              ${t.error ? html`<${Text} size="sm" c="red.4">${t.error}</${Text}>` : null}
            </div>`)}
          <div ref=${end}></div>
        </${ScrollArea}>
        <div style=${{ display: "flex", gap: 8 }}>
          <${TextInput} style=${{ flex: 1 }} placeholder="Type a question" value=${text} onChange=${e => setText(e.currentTarget.value)} onKeyDown=${e => { if (e.key === "Enter") send(); }} data-autofocus />
          <${Button} onClick=${send}>Ask</${Button}>
        </div>
      </div>
    </${Drawer}>`;
}
