/* ==========================================================================
   Language Learner v2 — frontend logic
   mic -> /api/transcribe -> /api/chat -> /api/tts -> speaker
   New: vocabulary table, persistent history, speed control, panel UI
   Bugs fixed: mic button, send button, TTS file leak (server-side)
   ========================================================================== */

"use strict";

const $ = (sel) => document.querySelector(sel);

// ---------------------------------------------------------------------------
// Elements
// ---------------------------------------------------------------------------
const messagesEl   = $("#messages");
const recordBtn    = $("#record-btn");
const recLabel     = recordBtn.querySelector(".rec-label");
const micIcon      = recordBtn.querySelector(".mic-icon");
const textInput    = $("#text-input");
const sendBtn      = $("#send-btn");
const scenarioSel  = $("#scenario");
const modeSeg      = $("#mode-seg");
const rateSlider   = $("#rate");
const rateVal      = $("#rate-val");
const ttsVoiceSel  = $("#tts-voice");
const statusbar    = $("#statusbar");
const toastEl      = $("#toast");
const clearBtn     = $("#clear-btn");
const vocabBtn     = $("#vocab-btn");
const historyBtn   = $("#history-btn");
const backdrop     = $("#panel-backdrop");

// ---------------------------------------------------------------------------
// State
// ---------------------------------------------------------------------------
const LS_KEY = "ll-settings-v2";

const state = {
  scenario:  "free_talk",
  mode:      "gentle",
  rate:      1.0,
  ttsVoice:  "wei",
  history:   [],   // [{role, content}]
  sessionId: null,
  recording: false,
  busy:      false,
};

function loadSettings() {
  try {
    const saved = JSON.parse(localStorage.getItem(LS_KEY) || "{}");
    if (saved.scenario) state.scenario = saved.scenario;
    if (["gentle","strict"].includes(saved.mode)) state.mode = saved.mode;
    if (saved.rate >= 0.5 && saved.rate <= 2.0) state.rate = saved.rate;
    if (["wei","mei","hao"].includes(saved.ttsVoice)) state.ttsVoice = saved.ttsVoice;
  } catch (_) {}

  scenarioSel.value  = state.scenario;
  rateSlider.value   = state.rate;
  rateVal.textContent = `${state.rate.toFixed(2)}×`;
  ttsVoiceSel.value  = state.ttsVoice;
  modeSeg.querySelectorAll("button").forEach((b) =>
    b.classList.toggle("active", b.dataset.mode === state.mode));
}

function saveSettings() {
  localStorage.setItem(LS_KEY, JSON.stringify({
    scenario: state.scenario,
    mode:     state.mode,
    rate:     state.rate,
    ttsVoice: state.ttsVoice,
  }));
}

// ---------------------------------------------------------------------------
// Session management
// ---------------------------------------------------------------------------
async function ensureSession() {
  if (state.sessionId) return state.sessionId;
  try {
    const resp = await fetch("/api/sessions", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ scenario: state.scenario }),
    });
    if (resp.ok) {
      const data = await resp.json();
      state.sessionId = data.session_id;
    }
  } catch (_) {}
  return state.sessionId;
}

// ---------------------------------------------------------------------------
// Toast
// ---------------------------------------------------------------------------
let toastTimer = null;
function showToast(message, isError = false) {
  toastEl.textContent = message;
  toastEl.classList.toggle("err", isError);
  toastEl.classList.remove("hidden");
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => toastEl.classList.add("hidden"), 4000);
}

// ---------------------------------------------------------------------------
// Status bar
// ---------------------------------------------------------------------------
function setStatus(itemId, level, detail) {
  const item = $(itemId);
  if (!item) return;
  const dot = item.querySelector(".dot");
  dot.classList.remove("ok","warn","err");
  dot.classList.add(level);
  const detailEl = item.querySelector(".detail");
  if (detailEl) detailEl.textContent = detail;
}

async function refreshHealth() {
  try {
    const resp = await fetch("/api/health");
    if (!resp.ok) throw new Error(`health ${resp.status}`);
    const h = await resp.json();

    // LLM
    if (h.llm_backend === "groq") {
      setStatus("#st-llm", h.groq_key_set ? "ok" : "err",
        h.groq_key_set ? `Groq · ${h.groq_model}` : "Groq key not set");
    } else {
      if (!h.llm_reachable) {
        setStatus("#st-llm", "err", "local LLM not running");
      } else if (!h.llm_models.includes(h.llm_model)) {
        setStatus("#st-llm", "warn", `up · model missing: ${h.llm_model}`);
      } else {
        setStatus("#st-llm", "ok", h.llm_model);
      }
    }

    // ASR
    if (h.asr_backend === "sensevoice") {
      setStatus("#st-asr", h.sensevoice_error ? "warn" : "ok",
        h.sensevoice_error ? `SenseVoice err · whisper fallback` :
        h.sensevoice_loaded ? "SenseVoice loaded" : "SenseVoice ready");
    } else {
      if (h.whisper_error) {
        setStatus("#st-asr", "err", h.whisper_error);
      } else {
        setStatus("#st-asr", "ok",
          `Whisper ${h.whisper_model} · ${h.whisper_loaded ? "loaded" : "ready"}`);
      }
    }

    // TTS
    if (h.tts_backend === "neutts") {
      setStatus("#st-tts", h.neutts_error ? "warn" : "ok",
        h.neutts_error ? "NeuTTS err · MOSS fallback" :
        h.neutts_loaded ? "NeuTTS loaded" : "NeuTTS ready");
    } else {
      setStatus("#st-tts", h.moss_voices?.length ? "ok" : "warn",
        h.moss_voices?.length ? "MOSS ready" : "MOSS not ready");
    }

    // ffmpeg
    setStatus("#st-ffmpeg", h.ffmpeg_found ? "ok" : "err",
      h.ffmpeg_found ? "on PATH" : "not found");

  } catch (_) {
    ["#st-llm","#st-asr","#st-tts","#st-ffmpeg"].forEach(id =>
      setStatus(id, "err", "server offline"));
  }
}

// ---------------------------------------------------------------------------
// Message rendering
// ---------------------------------------------------------------------------
function scrollToBottom() {
  messagesEl.scrollTop = messagesEl.scrollHeight;
}

function addUserMessage(text) {
  const msg = document.createElement("div");
  msg.className = "msg user";
  const body = document.createElement("div");
  body.className = "body";
  body.textContent = text;
  msg.appendChild(body);
  messagesEl.appendChild(msg);
  scrollToBottom();
}

function addThinking(label) {
  const el = document.createElement("div");
  el.className = "thinking";
  el.textContent = label;
  messagesEl.appendChild(el);
  scrollToBottom();
  return el;
}

function addAssistantMessage(reply) {
  const msg = document.createElement("div");
  msg.className = "msg assistant";

  if (reply.zh) {
    const zh = document.createElement("div");
    zh.className = "zh";
    zh.textContent = reply.zh;
    msg.appendChild(zh);
  }
  if (reply.pinyin) {
    const py = document.createElement("div");
    py.className = "pinyin";
    py.textContent = reply.pinyin;
    msg.appendChild(py);
  }
  if (reply.en) {
    const en = document.createElement("div");
    en.className = "en";
    en.textContent = reply.en;
    msg.appendChild(en);
  }
  if (reply.note) {
    const note = document.createElement("div");
    note.className = "note";
    note.textContent = reply.note;
    msg.appendChild(note);
  }

  // Vocabulary table
  if (reply.words && reply.words.length > 0) {
    const wordBox = document.createElement("div");
    wordBox.className = "word-table-wrap";
    const table = document.createElement("table");
    table.className = "word-table";
    table.innerHTML = `<thead><tr><th>汉字</th><th>Pínyin</th><th>English</th></tr></thead>`;
    const tbody = document.createElement("tbody");
    reply.words.forEach(w => {
      const tr = document.createElement("tr");
      tr.innerHTML = `<td class="wt-zh">${w.zh}</td><td class="wt-py">${w.pinyin}</td><td class="wt-en">${w.en}</td>`;
      tbody.appendChild(tr);
    });
    table.appendChild(tbody);
    wordBox.appendChild(table);
    msg.appendChild(wordBox);
  }

  // Replay button
  const actions = document.createElement("div");
  actions.className = "msg-actions";
  const replayBtn = document.createElement("button");
  replayBtn.className = "replay-btn";
  replayBtn.textContent = "🔊 Replay";
  replayBtn.addEventListener("click", () => playTts(reply.zh, replayBtn));
  actions.appendChild(replayBtn);
  msg.appendChild(actions);

  messagesEl.appendChild(msg);
  scrollToBottom();
}

function showIntro() {
  messagesEl.innerHTML = "";
  const msg = document.createElement("div");
  msg.className = "msg assistant";
  msg.innerHTML =
    '<div class="zh">你好！</div>' +
    '<div class="pinyin">nǐ hǎo!</div>' +
    '<div class="en">Hi! Press the mic and speak Mandarin (or English). ' +
    "I'll reply in Chinese with pinyin, translation, and a vocabulary table. " +
    'Pick a scenario above to practise something specific.</div>';
  messagesEl.appendChild(msg);
}

// ---------------------------------------------------------------------------
// TTS playback
// ---------------------------------------------------------------------------
let currentAudio = null;

async function playTts(text, btn) {
  if (!text) return;
  if (btn) { btn.disabled = true; btn.textContent = "🔊 …"; }
  try {
    const resp = await fetch("/api/tts", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ text, voice: state.ttsVoice, rate: state.rate }),
    });
    if (!resp.ok) {
      let detail = `TTS failed (${resp.status})`;
      try { detail = (await resp.json()).detail || detail; } catch (_) {}
      throw new Error(detail);
    }
    const blob = await resp.blob();
    if (currentAudio) {
      currentAudio.pause();
      URL.revokeObjectURL(currentAudio.src);
    }
    currentAudio = new Audio(URL.createObjectURL(blob));
    currentAudio.play();
  } catch (err) {
    showToast(err.message, true);
  } finally {
    if (btn) { btn.disabled = false; btn.textContent = "🔊 Replay"; }
  }
}

// ---------------------------------------------------------------------------
// Conversation pipeline
// ---------------------------------------------------------------------------
async function sendUserText(text) {
  text = text.trim();
  if (!text || state.busy) return;

  state.busy = true;
  sendBtn.disabled = true;
  recordBtn.disabled = true;    // FIX: also disable during chat
  textInput.value = "";

  addUserMessage(text);
  state.history.push({ role: "user", content: text });
  await ensureSession();

  const thinking = addThinking("Thinking");
  try {
    const resp = await fetch("/api/chat", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        text,
        scenario:  state.scenario,
        mode:      state.mode,
        history:   state.history,
        session_id: state.sessionId,
      }),
    });
    if (!resp.ok) {
      let detail = `Chat failed (${resp.status})`;
      try { detail = (await resp.json()).detail || detail; } catch (_) {}
      throw new Error(detail);
    }
    const reply = await resp.json();
    thinking.remove();
    addAssistantMessage(reply);
    if (reply.zh) {
      state.history.push({ role: "assistant", content: reply.zh });
      playTts(reply.zh, null);
    }
  } catch (err) {
    thinking.remove();
    showToast(err.message, true);
  } finally {
    // FIX: always re-enable all controls
    state.busy = false;
    sendBtn.disabled = false;
    recordBtn.disabled = false;
  }
}

async function processAudio(blob) {
  state.busy = true;
  sendBtn.disabled = true;
  recordBtn.disabled = true;

  const thinking = addThinking("Listening");
  let text = "";
  try {
    const form = new FormData();
    form.append("audio", blob, "recording.webm");
    const resp = await fetch("/api/transcribe", { method: "POST", body: form });
    if (!resp.ok) {
      let detail = `Transcribe failed (${resp.status})`;
      try { detail = (await resp.json()).detail || detail; } catch (_) {}
      throw new Error(detail);
    }
    const result = await resp.json();
    text = (result.text || "").trim();
  } catch (err) {
    thinking.remove();
    showToast(err.message, true);
    // FIX: re-enable controls on transcription error
    state.busy = false;
    sendBtn.disabled = false;
    recordBtn.disabled = false;
    return;
  } finally {
    thinking.remove();
  }

  if (!text) {
    showToast("I didn't catch that — try speaking a bit closer to the mic.", true);
    state.busy = false;
    sendBtn.disabled = false;
    recordBtn.disabled = false;
    return;
  }

  // sendUserText manages busy/disabled from here
  state.busy = false;
  await sendUserText(text);
}

// ---------------------------------------------------------------------------
// Recording (MediaRecorder)
// ---------------------------------------------------------------------------
let mediaRecorder = null;
let recordChunks  = [];
let micStream     = null;

function setRecordingUi(recording) {
  recordBtn.classList.toggle("recording", recording);
  recLabel.textContent = recording ? "Stop" : "Talk";
  micIcon.textContent  = recording ? "⏹" : "🎙️";
  recordBtn.title = recording
    ? "Press to stop and transcribe"
    : "Talk: press to record, press again to stop";
}

async function startRecording() {
  try {
    micStream = await navigator.mediaDevices.getUserMedia({ audio: true });
  } catch (_) {
    showToast("Microphone access was blocked. Check browser permissions.", true);
    return;
  }
  recordChunks = [];
  const mime = ["audio/webm;codecs=opus","audio/webm"].find(m => MediaRecorder.isTypeSupported(m));
  mediaRecorder = new MediaRecorder(micStream, mime ? { mimeType: mime } : undefined);
  mediaRecorder.ondataavailable = (e) => { if (e.data.size > 0) recordChunks.push(e.data); };
  mediaRecorder.onstop = () => {
    micStream.getTracks().forEach(t => t.stop());
    const blob = new Blob(recordChunks, { type: mime || "audio/webm" });
    recordChunks = [];
    if (blob.size > 0) processAudio(blob);
  };
  mediaRecorder.start();
  state.recording = true;
  setRecordingUi(true);
  showToast("Recording… press the mic again to stop.");
}

function stopRecording() {
  if (mediaRecorder && mediaRecorder.state !== "inactive") mediaRecorder.stop();
  state.recording = false;
  setRecordingUi(false);
}

recordBtn.addEventListener("click", () => {
  if (state.busy) return;
  if (state.recording) stopRecording();
  else startRecording();
});

// ---------------------------------------------------------------------------
// Vocabulary panel
// ---------------------------------------------------------------------------
async function openVocabPanel() {
  const panel = $("#vocab-panel");
  const list  = $("#vocab-list");
  list.innerHTML = '<p class="panel-empty">Loading…</p>';
  showPanel(panel);
  try {
    const resp = await fetch("/api/vocabulary");
    const words = await resp.json();
    if (!words.length) {
      list.innerHTML = '<p class="panel-empty">No words yet — start a conversation!</p>';
      return;
    }
    const table = document.createElement("table");
    table.className = "word-table vocab-panel-table";
    table.innerHTML = `<thead><tr><th>汉字</th><th>Pínyin</th><th>English</th><th>Seen</th></tr></thead>`;
    const tbody = document.createElement("tbody");
    words.forEach(w => {
      const tr = document.createElement("tr");
      tr.innerHTML = `<td class="wt-zh">${w.zh}</td><td class="wt-py">${w.pinyin}</td><td class="wt-en">${w.en}</td><td class="wt-count">${w.seen_count}×</td>`;
      tbody.appendChild(tr);
    });
    table.appendChild(tbody);
    list.innerHTML = "";
    list.appendChild(table);
  } catch (_) {
    list.innerHTML = '<p class="panel-empty">Could not load vocabulary.</p>';
  }
}

// ---------------------------------------------------------------------------
// History panel
// ---------------------------------------------------------------------------
async function openHistoryPanel() {
  const panel = $("#history-panel");
  const list  = $("#session-list");
  list.innerHTML = '<p class="panel-empty">Loading…</p>';
  showPanel(panel);
  try {
    const resp = await fetch("/api/sessions");
    const sessions = await resp.json();
    if (!sessions.length) {
      list.innerHTML = '<p class="panel-empty">No sessions yet.</p>';
      return;
    }
    list.innerHTML = "";
    sessions.forEach(s => {
      const item = document.createElement("div");
      item.className = "session-item";
      const date = new Date(s.created_at + "Z").toLocaleString();
      item.innerHTML = `
        <div class="session-meta">
          <span class="session-scenario">${s.scenario.replace(/_/g," ")}</span>
          <span class="session-date">${date}</span>
        </div>
        <button class="ghost-btn load-session-btn" data-id="${s.id}">Load</button>
      `;
      item.querySelector(".load-session-btn").addEventListener("click", () => loadSession(s.id));
      list.appendChild(item);
    });
  } catch (_) {
    list.innerHTML = '<p class="panel-empty">Could not load sessions.</p>';
  }
}

async function loadSession(sessionId) {
  hideAllPanels();
  try {
    const resp = await fetch(`/api/sessions/${sessionId}/messages`);
    const messages = await resp.json();
    state.history = [];
    messagesEl.innerHTML = "";
    state.sessionId = sessionId;
    messages.forEach(m => {
      if (m.role === "user") {
        addUserMessage(m.content);
        state.history.push({ role: "user", content: m.content });
      } else {
        const reply = {
          zh: m.zh || m.content,
          pinyin: m.pinyin || "",
          en: m.en || "",
          note: m.note || "",
          words: m.words || [],
        };
        addAssistantMessage(reply);
        state.history.push({ role: "assistant", content: m.zh || m.content });
      }
    });
    showToast("Session loaded.");
  } catch (_) {
    showToast("Could not load session.", true);
  }
}

// ---------------------------------------------------------------------------
// Panel helpers
// ---------------------------------------------------------------------------
function showPanel(panel) {
  hideAllPanels();
  panel.classList.remove("hidden");
  backdrop.classList.remove("hidden");
}

function hideAllPanels() {
  document.querySelectorAll(".side-panel").forEach(p => p.classList.add("hidden"));
  backdrop.classList.add("hidden");
}

document.querySelectorAll(".panel-close").forEach(btn => {
  btn.addEventListener("click", hideAllPanels);
});
backdrop.addEventListener("click", hideAllPanels);

vocabBtn.addEventListener("click", openVocabPanel);
historyBtn.addEventListener("click", openHistoryPanel);

// ---------------------------------------------------------------------------
// Controls wiring
// ---------------------------------------------------------------------------
sendBtn.addEventListener("click", () => sendUserText(textInput.value));
textInput.addEventListener("keydown", (e) => {
  if (e.key === "Enter") sendUserText(textInput.value);
});

scenarioSel.addEventListener("change", () => {
  state.scenario = scenarioSel.value;
  saveSettings();
});

modeSeg.addEventListener("click", (e) => {
  const btn = e.target.closest("button[data-mode]");
  if (!btn) return;
  modeSeg.querySelectorAll("button").forEach(b => b.classList.remove("active"));
  btn.classList.add("active");
  state.mode = btn.dataset.mode;
  saveSettings();
});

rateSlider.addEventListener("input", () => {
  state.rate = Number(rateSlider.value);
  rateVal.textContent = `${state.rate.toFixed(2)}×`;
  saveSettings();
});

ttsVoiceSel.addEventListener("change", () => {
  state.ttsVoice = ttsVoiceSel.value;
  saveSettings();
});

clearBtn.addEventListener("click", () => {
  if (state.recording) stopRecording();
  state.history  = [];
  state.sessionId = null;
  if (currentAudio) {
    currentAudio.pause();
    URL.revokeObjectURL(currentAudio.src);
    currentAudio = null;
  }
  showIntro();
  showToast("New conversation started.");
});

statusbar.addEventListener("click", refreshHealth);

// ---------------------------------------------------------------------------
// Boot
// ---------------------------------------------------------------------------
loadSettings();
showIntro();
refreshHealth();
setInterval(refreshHealth, 15000);
