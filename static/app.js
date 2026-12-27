/* ==========================================================================
   Language Learner v2.2 — frontend logic
   mic -> /api/transcribe -> /api/chat -> /api/tts -> speaker
   Voice output: NeuTTS (local) / Edge TTS (online) / browser speechSynthesis
   Phase 2: self-test masking, slow replay, spaced-repetition review, export
   ========================================================================== */

"use strict";

const $ = (sel) => document.querySelector(sel);

// ---------------------------------------------------------------------------
// Elements
// ---------------------------------------------------------------------------
const messagesEl    = $("#messages");
const recordBtn     = $("#record-btn");
const recLabel      = recordBtn.querySelector(".rec-label");
const micIcon       = recordBtn.querySelector(".mic-icon");
const textInput     = $("#text-input");
const sendBtn       = $("#send-btn");
const scenarioSel   = $("#scenario");
const modeSeg       = $("#mode-seg");
const maskSeg       = $("#mask-seg");
const rateSlider    = $("#rate");
const rateVal       = $("#rate-val");
const ttsVoiceSel   = $("#tts-voice");
const statusbar     = $("#statusbar");
const toastEl       = $("#toast");
const clearBtn      = $("#clear-btn");
const reviewBtn     = $("#review-btn");
const vocabBtn      = $("#vocab-btn");
const historyBtn    = $("#history-btn");
const settingsBtn   = $("#settings-btn");
const backdrop      = $("#panel-backdrop");
const reviewPanel   = $("#review-panel");
const reviewBody    = $("#review-body");
const vocabReviewBtn = $("#vocab-review-btn");

// Settings form
const setLlmBackend  = $("#set-llm-backend");
const setGroqModel   = $("#set-groq-model");
const setGroqKey     = $("#set-groq-key");
const setGroqClear   = $("#set-groq-clear");
const setGroqKeyState = $("#set-groq-key-state");
const setLlmBaseUrl  = $("#set-llm-base-url");
const setLlmModel    = $("#set-llm-model");
const setAsrBackend  = $("#set-asr-backend");
const setWhisperModel = $("#set-whisper-model");
const setWhisperLang = $("#set-whisper-lang");
const setTtsBackend  = $("#set-tts-backend");
const setTtsNote     = $("#set-tts-note");
const setAutoSpeak   = $("#set-auto-speak");
const settingsSave   = $("#settings-save");
const setTestVoice   = $("#set-test-voice");
const settingsStatus = $("#settings-status");
const groqFields     = $("#groq-fields");
const localFields    = $("#local-fields");

// ---------------------------------------------------------------------------
// Reference data
// ---------------------------------------------------------------------------
const VOICE_CATALOG = {
  neutts: [
    { id: "wei", label: "Wei (male)" },
    { id: "mei", label: "Mei (female)" },
    { id: "hao", label: "Hao (male)" },
  ],
  edge: [
    { id: "xiaoxiao", label: "Xiaoxiao (female)" },
    { id: "xiaoyi", label: "Xiaoyi (female)" },
    { id: "yunxi", label: "Yunxi (male)" },
    { id: "yunjian", label: "Yunjian (male)" },
    { id: "yunyang", label: "Yunyang (male)" },
    { id: "xiaobei", label: "Xiaobei (female, NE accent)" },
  ],
  browser: [],
};

const TTS_NOTES = {
  neutts:
    "Runs on your CPU and works offline after the one-time model download (~80 MB). " +
    "First use needs you to accept the license at huggingface.co/neuphonic/neutts-mini-1 and run " +
    "`hf auth login` (or set HF_TOKEN). If it fails, replies fall back to your browser voice.",
  edge:
    "Microsoft neural Mandarin voices — the most natural option, but needs internet. " +
    "Speed is adjusted naturally by the voice itself.",
  browser:
    "Uses your browser / OS built-in Mandarin voice. No downloads, no internet " +
    "(availability depends on your system).",
};

const SCENARIO_LABELS = {
  free_talk: "💬 Free talk",
  restaurant: "🍜 Restaurant",
  taxi: "🚕 Taxi / transport",
  hotel: "🏨 Hotel check-in",
  shopping: "🛍️ Shopping / market",
  airport: "✈️ Airport",
  emergency: "🆘 Emergency / help",
  directions: "🗺️ Directions",
};

const MODE_LABELS = { gentle: "Gentle", strict: "Strict" };

// ---------------------------------------------------------------------------
// State
// ---------------------------------------------------------------------------
const PREFS_KEY = "ll-prefs-v2";

const state = {
  scenario:   "free_talk",
  mode:       "gentle",
  rate:       1.0,
  autoSpeak:  true,
  hidePinyin:  false,        // self-test: blur pinyin until revealed
  hideEnglish: false,        // self-test: blur English until revealed
  ttsBackend: "neutts",      // from server settings
  ttsVoice:   "wei",         // NeuTTS voice
  edgeVoice:  "xiaoxiao",    // Edge TTS voice
  history:    [],            // [{role, content}] — prior turns only
  sessionId:  null,
  recording:  false,
  busy:       false,
  server:     null,          // last /api/settings payload
};

function loadPrefs() {
  try {
    const saved = JSON.parse(localStorage.getItem(PREFS_KEY) || "{}");
    if (saved.scenario && [...scenarioSel.options].some(o => o.value === saved.scenario)) {
      state.scenario = saved.scenario;
    }
    if (["gentle", "strict"].includes(saved.mode)) state.mode = saved.mode;
    if (typeof saved.rate === "number" && saved.rate >= 0.5 && saved.rate <= 2.0) state.rate = saved.rate;
    if (typeof saved.autoSpeak === "boolean") state.autoSpeak = saved.autoSpeak;
    if (typeof saved.hidePinyin === "boolean") state.hidePinyin = saved.hidePinyin;
    if (typeof saved.hideEnglish === "boolean") state.hideEnglish = saved.hideEnglish;
    if (typeof saved.sessionId === "string" && saved.sessionId) state.sessionId = saved.sessionId;
  } catch (_) {}

  scenarioSel.value = state.scenario;
  modeSeg.querySelectorAll("button").forEach(b =>
    b.classList.toggle("active", b.dataset.mode === state.mode));
  syncMaskButtons();
  rateSlider.value = String(state.rate);
  rateVal.textContent = `${state.rate.toFixed(2)}×`;
  setAutoSpeak.checked = state.autoSpeak;
}

function savePrefs() {
  try {
    localStorage.setItem(PREFS_KEY, JSON.stringify({
      scenario:    state.scenario,
      mode:        state.mode,
      rate:        state.rate,
      autoSpeak:   state.autoSpeak,
      hidePinyin:  state.hidePinyin,
      hideEnglish: state.hideEnglish,
      sessionId:   state.sessionId,
    }));
  } catch (_) {}
}

// ---------------------------------------------------------------------------
// Helpers
// ---------------------------------------------------------------------------
async function readError(resp, fallback) {
  try {
    const data = await resp.json();
    if (typeof data.detail === "string" && data.detail) return data.detail;
    if (Array.isArray(data.detail)) {
      return data.detail.map(d => d.msg || JSON.stringify(d)).join("; ") || fallback;
    }
  } catch (_) {}
  return fallback;
}

function parseServerDate(value) {
  if (!value) return new Date();
  const d = new Date(value.replace(" ", "T") + "Z");
  return isNaN(d.getTime()) ? new Date() : d;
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
  toastTimer = setTimeout(() => toastEl.classList.add("hidden"), isError ? 7000 : 4000);
}

// ---------------------------------------------------------------------------
// Server settings
// ---------------------------------------------------------------------------
function currentVoice(backend = state.ttsBackend) {
  if (backend === "edge") return state.edgeVoice;
  if (backend === "neutts") return state.ttsVoice;
  return undefined;
}

function applyServerSettings(s) {
  state.server = s;
  state.ttsBackend = ["neutts", "edge", "browser"].includes(s.tts_backend) ? s.tts_backend : "neutts";
  state.ttsVoice = s.tts_voice || "wei";
  state.edgeVoice = s.edge_voice || "xiaoxiao";
  browserFallbackNotified = false;
  renderVoiceSelect();
}

async function loadServerSettings() {
  try {
    const resp = await fetch("/api/settings");
    if (!resp.ok) throw new Error(`settings ${resp.status}`);
    applyServerSettings(await resp.json());
  } catch (_) {
    renderVoiceSelect();
  }
}

function renderVoiceSelect() {
  const backend = state.ttsBackend;
  const list = VOICE_CATALOG[backend] || [];
  ttsVoiceSel.innerHTML = "";
  if (!list.length) {
    const opt = document.createElement("option");
    opt.value = "system";
    opt.textContent = "System voice";
    ttsVoiceSel.appendChild(opt);
    ttsVoiceSel.disabled = true;
    return;
  }
  ttsVoiceSel.disabled = false;
  list.forEach(v => {
    const opt = document.createElement("option");
    opt.value = v.id;
    opt.textContent = v.label;
    ttsVoiceSel.appendChild(opt);
  });
  ttsVoiceSel.value = backend === "edge" ? state.edgeVoice : state.ttsVoice;
  if (ttsVoiceSel.selectedIndex < 0) ttsVoiceSel.selectedIndex = 0;
}

async function pushSetting(patch) {
  try {
    const resp = await fetch("/api/settings", {
      method: "PUT",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(patch),
    });
    if (!resp.ok) throw new Error(await readError(resp, `settings ${resp.status}`));
    applyServerSettings(await resp.json());
    refreshHealth();
  } catch (err) {
    showToast(`Could not save setting: ${err.message}`, true);
  }
}

// ---------------------------------------------------------------------------
// Status bar
// ---------------------------------------------------------------------------
function setStatus(itemId, level, detail) {
  const item = $(itemId);
  if (!item) return;
  const dot = item.querySelector(".dot");
  dot.classList.remove("ok", "warn", "err");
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
        h.groq_key_set ? `Groq · ${h.groq_model}` : "Groq key not set — open Settings");
    } else if (!h.llm_reachable) {
      setStatus("#st-llm", "err", "local LLM not running");
    } else if (!h.llm_models.includes(h.llm_model)) {
      setStatus("#st-llm", "warn", `up · model missing: ${h.llm_model}`);
    } else {
      setStatus("#st-llm", "ok", h.llm_model);
    }

    // ASR
    if (h.asr_backend === "sensevoice") {
      if (!h.sensevoice_installed) {
        setStatus("#st-asr", "warn", "not installed (lite mode)");
      } else if (h.sensevoice_error) {
        setStatus("#st-asr", "warn", "SenseVoice error · Whisper fallback");
      } else {
        setStatus("#st-asr", "ok",
          h.sensevoice_loaded ? "SenseVoice loaded" : "SenseVoice · loads on first use");
      }
    } else if (!h.whisper_installed) {
      setStatus("#st-asr", "warn", "faster-whisper not installed");
    } else if (h.whisper_error) {
      setStatus("#st-asr", "err", "Whisper error (see server console)");
    } else {
      setStatus("#st-asr", "ok",
        `Whisper ${h.whisper_model} · ${h.whisper_loaded ? "loaded" : "loads on first use"}`);
    }

    // TTS
    if (h.tts_backend === "neutts") {
      if (h.neutts_error) {
        setStatus("#st-tts", "warn", "NeuTTS error · browser fallback");
      } else if (!h.neutts_installed) {
        setStatus("#st-tts", "warn", "NeuTTS not installed · browser fallback");
      } else {
        setStatus("#st-tts", "ok",
          h.neutts_loaded ? "NeuTTS loaded" : "NeuTTS · downloads on first use");
      }
    } else if (h.tts_backend === "edge") {
      setStatus("#st-tts", h.edge_tts_installed ? "ok" : "warn",
        h.edge_tts_installed ? "Edge TTS · online" : "Edge TTS not installed");
    } else {
      setStatus("#st-tts", "ok", "Browser voice");
    }

    // ffmpeg (only needed by the Whisper fallback)
    setStatus("#st-ffmpeg", h.ffmpeg_found ? "ok" : "warn",
      h.ffmpeg_found ? "on PATH" : "not found (optional)");
  } catch (_) {
    ["#st-llm", "#st-asr", "#st-tts", "#st-ffmpeg"].forEach(id =>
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

// ---------------------------------------------------------------------------
// Self-test masking — blur pinyin / English until clicked
// ---------------------------------------------------------------------------
const MASK_LABELS = { pinyin: "pinyin", english: "English" };

function syncMaskButtons() {
  maskSeg.querySelectorAll("button[data-mask]").forEach(btn => {
    const on = btn.dataset.mask === "pinyin" ? state.hidePinyin : state.hideEnglish;
    btn.classList.toggle("active", on);
    btn.setAttribute("aria-pressed", on ? "true" : "false");
  });
}

function applyMask(el) {
  const kind = el.dataset.maskKind;
  const hide = kind === "pinyin" ? state.hidePinyin : state.hideEnglish;
  const wasSecret = el.classList.contains("secret");
  el.classList.toggle("secret", hide);
  if (!hide || !wasSecret) {
    // Freshly hidden (or showing again): always start blurred, never pre-revealed.
    el.classList.remove("revealed");
  }
  if (hide) {
    el.setAttribute("tabindex", "0");
    el.setAttribute("role", "button");
    el.setAttribute("aria-label", `${MASK_LABELS[kind] || "Answer"} hidden — click to reveal`);
    el.title = `Click to reveal ${MASK_LABELS[kind] || "answer"}`;
  } else {
    el.removeAttribute("tabindex");
    el.removeAttribute("role");
    el.removeAttribute("aria-label");
    el.removeAttribute("title");
  }
}

function bindMask(el, kind) {
  el.dataset.maskKind = kind;
  el.classList.add("mask-target");
  const reveal = () => {
    if (!el.classList.contains("secret") || el.classList.contains("revealed")) return;
    el.classList.add("revealed");
  };
  el.addEventListener("click", reveal);
  el.addEventListener("keydown", (e) => {
    if (e.key !== "Enter" && e.key !== " ") return;
    if (!el.classList.contains("secret")) return;
    e.preventDefault();
    reveal();
  });
  applyMask(el);
  return el;
}

function applyMaskPrefs() {
  document.querySelectorAll(".mask-target").forEach(applyMask);
}

function createMaskedLine(className, text, kind) {
  const line = document.createElement("div");
  line.className = className;
  const span = document.createElement("span");
  span.className = "mask-text";
  span.textContent = text;
  line.appendChild(span);
  if (kind) bindMask(line, kind);
  return line;
}

function buildWordTable(words, showCount = false) {
  const wrap = document.createElement("div");
  wrap.className = "word-table-wrap";
  const table = document.createElement("table");
  table.className = "word-table";

  const thead = document.createElement("thead");
  const headRow = document.createElement("tr");
  const headers = ["汉字", "Pīnyīn", "English"].concat(showCount ? ["Seen"] : []);
  headers.forEach(text => {
    const th = document.createElement("th");
    th.textContent = text;
    headRow.appendChild(th);
  });
  thead.appendChild(headRow);
  table.appendChild(thead);

  const tbody = document.createElement("tbody");
  words.forEach(w => {
    const tr = document.createElement("tr");
    const cells = [
      [w && w.zh, "wt-zh"],
      [w && w.pinyin, "wt-py"],
      [w && w.en, "wt-en"],
    ];
    if (showCount) cells.push([`${(w && w.seen_count) ?? 1}×`, "wt-count"]);
    cells.forEach(([value, cls]) => {
      const td = document.createElement("td");
      td.className = cls;
      const text = value == null ? "" : String(value);
      if (cls === "wt-zh" && text.trim()) {
        // Click (or keyboard-activate) a word to hear just that word.
        const btn = document.createElement("button");
        btn.type = "button";
        btn.className = "word-speak";
        btn.dataset.swapLabel = "false";   // keep the word visible while synthesis runs
        btn.title = `Hear “${text}”`;
        btn.setAttribute("aria-label", `Hear ${text} pronounced`);
        const wordSpan = document.createElement("span");
        wordSpan.className = "word-speak-text";
        wordSpan.textContent = text;
        const icon = document.createElement("span");
        icon.className = "word-speak-icon";
        icon.setAttribute("aria-hidden", "true");
        icon.textContent = "🔊";
        btn.append(wordSpan, icon);
        btn.addEventListener("click", () => playTts(text, btn));
        td.appendChild(btn);
      } else if ((cls === "wt-py" || cls === "wt-en") && text.trim()) {
        const span = document.createElement("span");
        span.className = "mask-text";
        span.textContent = text;
        td.appendChild(span);
        bindMask(td, cls === "wt-py" ? "pinyin" : "english");
      } else {
        td.textContent = text;
      }
      tr.appendChild(td);
    });
    tbody.appendChild(tr);
  });
  table.appendChild(tbody);
  wrap.appendChild(table);
  return wrap;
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
    msg.appendChild(createMaskedLine("pinyin", reply.pinyin, "pinyin"));
  }
  if (reply.en) {
    msg.appendChild(createMaskedLine("en", reply.en, "english"));
  }
  if (reply.note) {
    const note = document.createElement("div");
    note.className = "note";
    note.textContent = reply.note;
    msg.appendChild(note);
  }

  if (Array.isArray(reply.words) && reply.words.length > 0) {
    msg.appendChild(buildWordTable(reply.words));
  }

  if (reply.zh) {
    const actions = document.createElement("div");
    actions.className = "msg-actions";
    const replayBtn = document.createElement("button");
    replayBtn.className = "replay-btn";
    replayBtn.textContent = "🔊 Replay";
    replayBtn.title = "Replay the sentence at your current speed";
    replayBtn.addEventListener("click", () => playTts(reply.zh, replayBtn));
    const slowBtn = document.createElement("button");
    slowBtn.className = "replay-btn slow-btn";
    slowBtn.textContent = "🐢 Slow";
    slowBtn.title = "Replay the sentence slowly (0.6×)";
    slowBtn.addEventListener("click", () => playTts(reply.zh, slowBtn, { rate: slowRate() }));
    actions.append(replayBtn, slowBtn);
    msg.appendChild(actions);
  }

  messagesEl.appendChild(msg);
  scrollToBottom();
}

function showIntro() {
  messagesEl.innerHTML = "";
  const msg = document.createElement("div");
  msg.className = "msg assistant";
  const zh = document.createElement("div");
  zh.className = "zh";
  zh.textContent = "你好！";
  msg.appendChild(zh);
  msg.appendChild(createMaskedLine("pinyin", "nǐ hǎo!", "pinyin"));
  msg.appendChild(createMaskedLine("en",
    "Hi! Press the mic and speak Mandarin (or English), or just type. " +
    "I'll reply in Chinese with pinyin, translation, and a vocabulary table. " +
    "Pick a scenario above to practise something specific.", "english"));
  messagesEl.appendChild(msg);
}

// ---------------------------------------------------------------------------
// TTS playback
// ---------------------------------------------------------------------------
let currentAudio = null;
let currentAudioUrl = null;
let ttsSeq = 0;
let browserFallbackNotified = false;

function stopPlayback() {
  ttsSeq++;
  if (currentAudio) {
    try { currentAudio.pause(); } catch (_) {}
    currentAudio = null;
  }
  if (currentAudioUrl) {
    URL.revokeObjectURL(currentAudioUrl);
    currentAudioUrl = null;
  }
  try {
    if ("speechSynthesis" in window) window.speechSynthesis.cancel();
  } catch (_) {}
}

function pickZhVoice() {
  if (!("speechSynthesis" in window)) return null;
  const voices = window.speechSynthesis.getVoices() || [];
  // Voices may not be loaded yet (returns empty list briefly) — treat as "unknown".
  if (!voices.length) return undefined;
  const zh = voices.filter(v => /^zh(\b|[-_])/i.test(v.lang || ""));
  if (!zh.length) return null;
  return (
    zh.find(v => /zh[-_]CN/i.test(v.lang) && /xiaoxiao|natural|online/i.test(v.name)) ||
    zh.find(v => /zh[-_]CN/i.test(v.lang)) ||
    zh[0]
  );
}

function browserSpeak(text, rate) {
  if (!("speechSynthesis" in window)) return false;
  const voice = pickZhVoice();
  if (voice === null) return false;
  const utter = new SpeechSynthesisUtterance(text);
  if (voice) utter.voice = voice;
  utter.lang = (voice && voice.lang) || "zh-CN";
  utter.rate = Math.min(2.0, Math.max(0.5, Number(rate) || 1.0));
  try {
    window.speechSynthesis.cancel();
    window.speechSynthesis.speak(utter);
  } catch (_) {
    return false;
  }
  return true;
}

const SLOW_RATE = 0.6;

// Never slower than the user's own speed setting.
function slowRate() {
  return Math.min(state.rate, SLOW_RATE);
}

async function playTts(text, btn, override) {
  if (!text || !text.trim()) return;
  const opts = override || {};
  const backend = opts.backend || state.ttsBackend;
  const rate = opts.rate != null ? opts.rate : state.rate;
  const voice = opts.voice !== undefined ? opts.voice : currentVoice(backend);

  stopPlayback();
  const seq = ttsSeq;
  const original = btn ? btn.textContent : "";
  const swapLabel = !btn || btn.dataset.swapLabel !== "false";
  if (btn) {
    btn.disabled = true;
    btn.classList.add("loading");
    if (swapLabel) btn.textContent = "🔊 …";
  }

  try {
    if (backend === "browser") {
      if (!browserSpeak(text, rate)) {
        showToast("No Mandarin browser voice found. Choose NeuTTS or Edge TTS in Settings.", true);
      }
      return;
    }

    let resp;
    try {
      resp = await fetch("/api/tts", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ text, backend, voice, rate }),
      });
    } catch (_) {
      throw new Error("Cannot reach the server for speech.");
    }
    if (!resp.ok) {
      throw new Error(await readError(resp, `TTS failed (${resp.status})`));
    }
    const blob = await resp.blob();
    if (seq !== ttsSeq) return;   // stopped or superseded while downloading

    const url = URL.createObjectURL(blob);
    currentAudioUrl = url;
    const audio = new Audio(url);
    currentAudio = audio;
    audio.preservesPitch = true;
    // NeuTTS renders at natural speed; slow down / speed up at playback time.
    if (backend !== "edge") audio.playbackRate = Math.min(2.0, Math.max(0.5, Number(rate) || 1.0));
    audio.addEventListener("ended", () => {
      if (currentAudioUrl === url) {
        URL.revokeObjectURL(url);
        currentAudioUrl = null;
        currentAudio = null;
      }
    });
    await audio.play();
  } catch (err) {
    if (seq !== ttsSeq) return;   // user stopped playback, not a failure
    if (err && err.name === "NotAllowedError") {
      showToast("Browser blocked autoplay — press 🔊 Replay to hear it.");
      return;
    }
    // Final fallback: browser's built-in Mandarin voice
    if (browserSpeak(text, rate)) {
      if (!browserFallbackNotified) {
        browserFallbackNotified = true;
        const reason = String(err && err.message || "unavailable").slice(0, 120);
        showToast(`Server TTS unavailable — using your browser voice. (${reason})`);
      }
      return;
    }
    showToast(String(err && err.message || "TTS failed"), true);
  } finally {
    if (btn) {
      btn.disabled = false;
      btn.classList.remove("loading");
      if (swapLabel) btn.textContent = original || "🔊 Replay";
    }
  }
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
      savePrefs();
    }
  } catch (_) {}
  return state.sessionId;
}

// ---------------------------------------------------------------------------
// Conversation pipeline
// ---------------------------------------------------------------------------
async function sendUserText(text) {
  text = (text || "").trim();
  if (!text || state.busy) return;

  state.busy = true;
  sendBtn.disabled = true;
  recordBtn.disabled = true;
  textInput.value = "";

  addUserMessage(text);
  const thinking = addThinking("Thinking");
  try {
    const sessionId = await ensureSession();
    const resp = await fetch("/api/chat", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        text,
        scenario:  state.scenario,
        mode:      state.mode,
        history:   state.history,   // prior turns only; server appends `text`
        session_id: sessionId,
      }),
    });
    if (!resp.ok) throw new Error(await readError(resp, `Chat failed (${resp.status})`));
    const reply = await resp.json();
    thinking.remove();
    addAssistantMessage(reply);
    // Only commit to history after a successful reply (a failed turn must not repeat).
    state.history.push({ role: "user", content: text });
    if (reply.zh) {
      state.history.push({ role: "assistant", content: reply.zh });
      if (state.autoSpeak) playTts(reply.zh, null);
    }
  } catch (err) {
    thinking.remove();
    showToast(err.message, true);
  } finally {
    state.busy = false;
    sendBtn.disabled = false;
    recordBtn.disabled = false;
  }
}

async function processAudio(blob, filename) {
  state.busy = true;
  sendBtn.disabled = true;
  recordBtn.disabled = true;

  const thinking = addThinking("Listening");
  // The first transcription after launch loads SenseVoice (~10–20 s on CPU; longer if it
  // still has to download the model) — explain the wait instead of looking frozen.
  const slowHint = setTimeout(() => {
    thinking.textContent = "Listening… loading the speech model (first run can take a minute)";
  }, 3000);
  // Never let the UI hang forever on a stalled connection.
  const controller = new AbortController();
  const timeoutId = setTimeout(() => controller.abort(), 300000);
  let text = "";
  let failed = false;
  try {
    const form = new FormData();
    form.append("audio", blob, filename || "recording.webm");
    const resp = await fetch("/api/transcribe", { method: "POST", body: form, signal: controller.signal });
    if (!resp.ok) throw new Error(await readError(resp, `Transcribe failed (${resp.status})`));
    const result = await resp.json();
    text = (result.text || "").trim();
  } catch (err) {
    failed = true;
    const message = err && err.name === "AbortError"
      ? "Transcription timed out — the speech model may still be loading. Please try again."
      : (err && err.message) || "Transcription failed";
    showToast(message, true);
  } finally {
    clearTimeout(timeoutId);
    clearTimeout(slowHint);
    thinking.remove();
    state.busy = false;
    sendBtn.disabled = false;
    recordBtn.disabled = false;
  }

  if (failed) return;
  if (!text) {
    showToast("I didn't catch that — try speaking a bit closer to the mic.", true);
    return;
  }
  await sendUserText(text);
}

// ---------------------------------------------------------------------------
// Recording (MediaRecorder)
// ---------------------------------------------------------------------------
let mediaRecorder = null;
let recordChunks  = [];
let micStream     = null;
let recordTimer   = null;
let recordStartedAt = 0;
let discardRecording = false;
const MAX_RECORD_MS = 60000;

function setRecordingUi(recording) {
  recordBtn.classList.toggle("recording", recording);
  micIcon.textContent = recording ? "⏹" : "🎙️";
  recordBtn.title = recording
    ? "Press to stop and transcribe"
    : "Talk: press to record, press again to stop";

  if (recordTimer) {
    clearInterval(recordTimer);
    recordTimer = null;
  }
  if (!recording) {
    recLabel.textContent = "Talk";
    return;
  }
  recLabel.textContent = "Stop 0:00";
  recordTimer = setInterval(() => {
    const elapsed = Date.now() - recordStartedAt;
    const secs = Math.floor(elapsed / 1000);
    recLabel.textContent = `Stop ${Math.floor(secs / 60)}:${String(secs % 60).padStart(2, "0")}`;
    if (elapsed >= MAX_RECORD_MS) {
      stopRecording();
      showToast("Stopped at 60 s — sending to transcription.");
    }
  }, 250);
}

async function startRecording() {
  stopPlayback();   // don't record the tutor's own voice
  try {
    micStream = await navigator.mediaDevices.getUserMedia({ audio: true });
  } catch (_) {
    showToast("Microphone access was blocked. Check browser permissions.", true);
    return;
  }

  discardRecording = false;
  recordChunks = [];
  const candidates = ["audio/webm;codecs=opus", "audio/webm", "audio/mp4", "audio/ogg;codecs=opus"];
  const mime = candidates.find(m => window.MediaRecorder && MediaRecorder.isTypeSupported(m)) || "";
  try {
    mediaRecorder = new MediaRecorder(micStream, mime ? { mimeType: mime } : undefined);
  } catch (_) {
    stopMicStream();
    showToast("Could not start recording in this browser.", true);
    return;
  }

  mediaRecorder.ondataavailable = (e) => { if (e.data.size > 0) recordChunks.push(e.data); };
  mediaRecorder.onstop = () => {
    stopMicStream();
    state.recording = false;
    setRecordingUi(false);
    const chunks = recordChunks;
    recordChunks = [];
    if (discardRecording) {
      discardRecording = false;
      return;
    }
    const type = (mediaRecorder && mediaRecorder.mimeType) || mime || "audio/webm";
    const blob = new Blob(chunks, { type });
    if (blob.size < 800) {
      showToast("That recording was too short — press Talk and speak a little longer.", true);
      return;
    }
    const ext = type.includes("mp4") ? "m4a" : type.includes("ogg") ? "ogg" : "webm";
    processAudio(blob, `recording.${ext}`);
  };

  mediaRecorder.start();
  state.recording = true;
  recordStartedAt = Date.now();
  setRecordingUi(true);
  showToast("Recording… press the mic again to stop (max 60 s).");
}

function stopMicStream() {
  if (micStream) {
    micStream.getTracks().forEach(t => t.stop());
    micStream = null;
  }
}

function stopRecording() {
  if (mediaRecorder && mediaRecorder.state !== "inactive") {
    mediaRecorder.stop();
  } else {
    stopMicStream();
    state.recording = false;
    setRecordingUi(false);
  }
}

function cancelRecording() {
  if (!state.recording) return;
  discardRecording = true;
  if (mediaRecorder && mediaRecorder.state !== "inactive") {
    mediaRecorder.stop();
  } else {
    stopMicStream();
    state.recording = false;
    setRecordingUi(false);
  }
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
    if (!resp.ok) throw new Error(`vocab ${resp.status}`);
    const words = await resp.json();
    list.innerHTML = "";
    if (!words.length) {
      list.innerHTML = '<p class="panel-empty">No words yet — start a conversation!</p>';
      return;
    }
    list.appendChild(buildWordTable(words, true));
  } catch (_) {
    list.innerHTML = '<p class="panel-empty">Could not load vocabulary.</p>';
  }
}

// ---------------------------------------------------------------------------
// Vocabulary review — spaced-repetition flashcards with audio
// ---------------------------------------------------------------------------
const review = {
  queue: [],          // cards still to see this round
  current: null,
  answerShown: false,
  total: 0,           // words in the bank
  due: 0,             // words due now (server count)
  nextDue: null,      // earliest future due_at (UTC string)
  knownCount: 0,      // "Know" ratings this session
  againCount: 0,      // "Again" ratings this session
  feedback: "",
  busy: false,
};

function dueInLabel(days) {
  if (!days || days < 1) return "in 10 minutes";
  if (days === 1) return "tomorrow";
  return `in ${days} days`;
}

function formatNextDue(value) {
  if (!value) return "";
  const diff = parseServerDate(value).getTime() - Date.now();
  if (diff <= 0) return "now";
  const mins = Math.max(1, Math.round(diff / 60000));
  if (mins < 60) return `in ${mins} min`;
  const hrs = Math.round(mins / 60);
  if (hrs < 24) return `in ${hrs} h`;
  const days = Math.round(hrs / 24);
  if (days === 1) return "tomorrow";
  return `in ${days} days`;
}

function reviewStatsLine() {
  if (!review.total) return "Your word bank is empty";
  return `${review.due} due now · ${review.total} word${review.total === 1 ? "" : "s"} in your bank`;
}

async function openReviewPanel() {
  showPanel(reviewPanel);
  reviewBody.innerHTML = '<p class="panel-empty">Loading…</p>';
  await loadReviewQueue();
}

async function loadReviewQueue() {
  try {
    const resp = await fetch("/api/review?limit=50");
    if (!resp.ok) throw new Error(await readError(resp, `review ${resp.status}`));
    const data = await resp.json();
    review.queue = Array.isArray(data.cards) ? data.cards : [];
    review.total = Number(data.total) || 0;
    review.due = Number(data.due) || 0;
    review.nextDue = data.next_due || null;
    review.knownCount = 0;
    review.againCount = 0;
    review.feedback = "";
    renderReview();
  } catch (err) {
    review.queue = [];
    review.current = null;
    review.total = 0;
    review.due = 0;
    reviewBody.innerHTML = "";
    const p = document.createElement("p");
    p.className = "panel-empty";
    p.textContent = "Could not load your vocabulary for review.";
    reviewBody.appendChild(p);
    showToast((err && err.message) || "Review failed to load", true);
  }
}

function renderReview() {
  reviewBody.innerHTML = "";
  const stats = document.createElement("div");
  stats.className = "review-stats";
  stats.textContent = reviewStatsLine();
  reviewBody.appendChild(stats);

  if (review.feedback && review.queue.length) {
    const feedback = document.createElement("p");
    feedback.className = "review-feedback";
    feedback.textContent = review.feedback;
    reviewBody.appendChild(feedback);
  }

  if (!review.queue.length) {
    renderReviewDone();
    return;
  }
  review.current = review.queue[0];
  review.answerShown = false;
  renderReviewCard();
}

function renderReviewCard() {
  const card = review.current;
  const wrap = document.createElement("div");
  wrap.className = "flashcard";

  const zh = document.createElement("div");
  zh.className = "flashcard-zh";
  zh.textContent = card.zh;

  const tools = document.createElement("div");
  tools.className = "flashcard-tools";
  const hearBtn = document.createElement("button");
  hearBtn.type = "button";
  hearBtn.className = "replay-btn hear-card-btn";
  hearBtn.textContent = "🔊 Hear word";
  hearBtn.addEventListener("click", () => playTts(card.zh, hearBtn));
  const slowBtn = document.createElement("button");
  slowBtn.type = "button";
  slowBtn.className = "replay-btn slow-btn";
  slowBtn.textContent = "🐢 Slow";
  slowBtn.addEventListener("click", () => playTts(card.zh, slowBtn, { rate: slowRate() }));
  tools.append(hearBtn, slowBtn);

  const answer = document.createElement("div");
  answer.className = "flashcard-answer hidden";
  const py = document.createElement("div");
  py.className = "flashcard-pinyin";
  py.textContent = card.pinyin || "";
  const en = document.createElement("div");
  en.className = "flashcard-en";
  en.textContent = card.en || "";
  const meta = document.createElement("div");
  meta.className = "flashcard-meta";
  const seen = Number(card.seen_count) || 1;
  const reps = Number(card.reps) || 0;
  meta.textContent = `Seen in chat ${seen}× · reviewed ${reps} time${reps === 1 ? "" : "s"}` +
    (card.due_at ? "" : " · new word");
  answer.append(py, en, meta);

  const showBtn = document.createElement("button");
  showBtn.type = "button";
  showBtn.className = "primary-btn show-answer-btn";
  showBtn.textContent = "Show answer";
  showBtn.addEventListener("click", revealReviewAnswer);

  const rating = document.createElement("div");
  rating.className = "rating-row hidden";
  const againBtn = document.createElement("button");
  againBtn.type = "button";
  againBtn.className = "rate-btn again";
  againBtn.textContent = "Again";
  againBtn.title = "Didn't remember — see it again this session (key 1)";
  againBtn.addEventListener("click", () => rateReview("again"));
  const knowBtn = document.createElement("button");
  knowBtn.type = "button";
  knowBtn.className = "rate-btn know";
  knowBtn.textContent = "Know";
  knowBtn.title = "Remembered — schedule the next review (key 2)";
  knowBtn.addEventListener("click", () => rateReview("know"));
  rating.append(againBtn, knowBtn);

  const hint = document.createElement("p");
  hint.className = "review-hint";
  hint.textContent = "Space = show answer · 1 = Again · 2 = Know";

  wrap.append(zh, tools, answer, showBtn, rating, hint);
  reviewBody.appendChild(wrap);

  const progress = document.createElement("div");
  progress.className = "review-progress";
  progress.textContent = `${review.queue.length} left in this round` +
    (review.knownCount ? ` · ${review.knownCount} known` : "");
  reviewBody.appendChild(progress);
}

function renderReviewDone() {
  review.current = null;
  review.answerShown = false;
  const box = document.createElement("div");
  box.className = "review-done";
  const emoji = document.createElement("div");
  emoji.className = "review-done-emoji";
  emoji.textContent = review.total ? "🎉" : "📚";
  const title = document.createElement("h3");
  const info = document.createElement("p");
  info.className = "review-done-text";
  if (!review.total) {
    title.textContent = "No words to review yet";
    info.textContent = "Chat a little first — words from the tutor's replies land here, then come back to review them.";
  } else if (review.knownCount) {
    title.textContent = "All done for now!";
    info.textContent = `Reviewed ${review.knownCount} word${review.knownCount === 1 ? "" : "s"}` +
      (review.againCount ? ` · ${review.againCount} needed another look` : "") + ".";
  } else {
    title.textContent = "Nothing due right now";
    info.textContent = review.nextDue
      ? `Your next review is ${formatNextDue(review.nextDue)}.`
      : "Your word bank is up to date.";
  }
  box.append(emoji, title, info);
  reviewBody.appendChild(box);

  if (review.total) {
    const next = document.createElement("p");
    next.className = "review-next";
    if (review.due > 0) {
      next.textContent = `${review.due} more word${review.due === 1 ? "" : "s"} due now.`;
    } else if (review.nextDue) {
      next.textContent = `Next review ${formatNextDue(review.nextDue)}.`;
    } else {
      next.textContent = "Nothing else scheduled.";
    }
    reviewBody.appendChild(next);
  }

  const actions = document.createElement("div");
  actions.className = "review-done-actions";
  if (review.due > 0) {
    const moreBtn = document.createElement("button");
    moreBtn.type = "button";
    moreBtn.className = "primary-btn";
    moreBtn.textContent = `Review more (${review.due})`;
    moreBtn.addEventListener("click", () => loadReviewQueue());
    actions.appendChild(moreBtn);
  }
  const closeBtn = document.createElement("button");
  closeBtn.type = "button";
  closeBtn.className = "ghost-btn";
  closeBtn.textContent = review.total ? "Close" : "Back to chat";
  closeBtn.addEventListener("click", hideAllPanels);
  actions.appendChild(closeBtn);
  reviewBody.appendChild(actions);
}

function revealReviewAnswer() {
  if (!review.current || review.answerShown) return;
  review.answerShown = true;
  const answer = reviewBody.querySelector(".flashcard-answer");
  const rating = reviewBody.querySelector(".rating-row");
  const showBtn = reviewBody.querySelector(".show-answer-btn");
  if (answer) answer.classList.remove("hidden");
  if (rating) rating.classList.remove("hidden");
  if (showBtn) showBtn.classList.add("hidden");
  // User gesture just happened — safe to pronounce the word while revealing it.
  playTts(review.current.zh, null);
}

async function rateReview(rating) {
  if (!review.current || !review.answerShown || review.busy) return;
  const card = review.current;
  review.busy = true;
  reviewBody.querySelectorAll(".rate-btn").forEach(b => { b.disabled = true; });
  try {
    const resp = await fetch("/api/review", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ zh: card.zh, rating }),
    });
    if (!resp.ok) throw new Error(await readError(resp, `review ${resp.status}`));
    const updated = await resp.json();
    review.due = Number(updated.due) || 0;
    review.total = Number(updated.total) || review.total;
    review.nextDue = updated.next_due || null;
    review.queue.shift();
    if (rating === "know") {
      review.knownCount++;
      review.feedback = `“${card.zh}” saved — next review ${dueInLabel(Number(updated.interval_days) || 0)}.`;
    } else {
      review.againCount++;
      // Put the word back at the end of this round so it gets another chance.
      review.queue.push(Object.assign({}, card, updated));
      review.feedback = `“${card.zh}” will come back later in this round, then again in 10 minutes.`;
    }
    renderReview();
  } catch (err) {
    showToast((err && err.message) || "Could not save review", true);
    reviewBody.querySelectorAll(".rate-btn").forEach(b => { b.disabled = false; });
  } finally {
    review.busy = false;
  }
}

document.addEventListener("keydown", (e) => {
  if (reviewPanel.classList.contains("hidden") || !review.current) return;
  const target = e.target;
  const tag = (target && target.tagName ? target.tagName : "").toLowerCase();
  if (tag === "input" || tag === "textarea" || tag === "select") return;
  const onControl = !!(target && target.closest && target.closest("button, a"));
  if (!review.answerShown && (e.key === " " || e.key === "Enter") && !onControl) {
    e.preventDefault();
    revealReviewAnswer();
  } else if (review.answerShown && e.key === "1") {
    e.preventDefault();
    rateReview("again");
  } else if (review.answerShown && e.key === "2") {
    e.preventDefault();
    rateReview("know");
  }
});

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
    if (!resp.ok) throw new Error(`sessions ${resp.status}`);
    const sessions = await resp.json();
    if (!sessions.length) {
      list.innerHTML = '<p class="panel-empty">No sessions yet.</p>';
      return;
    }
    list.innerHTML = "";
    sessions.forEach(s => list.appendChild(buildSessionItem(s)));
  } catch (_) {
    list.innerHTML = '<p class="panel-empty">Could not load sessions.</p>';
  }
}

function buildSessionItem(s) {
  const item = document.createElement("div");
  item.className = "session-item";

  const meta = document.createElement("div");
  meta.className = "session-meta";

  const title = document.createElement("span");
  title.className = "session-scenario";
  title.textContent = SCENARIO_LABELS[s.scenario] || String(s.scenario || "chat").replace(/_/g, " ");

  const date = document.createElement("span");
  date.className = "session-date";
  const when = parseServerDate(s.last_at || s.created_at).toLocaleString();
  const count = Number(s.message_count) || 0;
  date.textContent = `${when} · ${Math.ceil(count / 2)} turns`;

  const preview = document.createElement("span");
  preview.className = "session-preview";
  preview.textContent = s.last_message || "";

  meta.append(title, date, preview);

  const actions = document.createElement("div");
  actions.className = "session-actions";

  const loadBtn = document.createElement("button");
  loadBtn.className = "ghost-btn load-session-btn";
  loadBtn.textContent = "Load";
  loadBtn.addEventListener("click", () => loadSession(s.id));

  const delBtn = document.createElement("button");
  delBtn.className = "ghost-btn load-session-btn danger";
  delBtn.textContent = "Delete";
  delBtn.addEventListener("click", () => deleteSession(s.id));

  actions.append(loadBtn, delBtn);
  item.append(meta, actions);
  return item;
}

async function deleteSession(sessionId) {
  if (!window.confirm("Delete this conversation from your history?")) return;
  try {
    const resp = await fetch(`/api/sessions/${encodeURIComponent(sessionId)}`, { method: "DELETE" });
    if (!resp.ok) throw new Error(await readError(resp, `delete ${resp.status}`));
    if (sessionId === state.sessionId) startNewChat(true);
    showToast("Session deleted.");
    await openHistoryPanel();
  } catch (err) {
    showToast(`Could not delete session: ${err.message}`, true);
  }
}

async function loadSession(sessionId, opts = {}) {
  try {
    const resp = await fetch(`/api/sessions/${encodeURIComponent(sessionId)}`);
    if (resp.status === 404) {
      if (state.sessionId === sessionId) {
        state.sessionId = null;
        savePrefs();
      }
      if (!opts.silent) showToast("That session no longer exists.", true);
      return false;
    }
    if (!resp.ok) throw new Error(`session ${resp.status}`);
    const data = await resp.json();

    hideAllPanels();
    stopPlayback();
    state.history = [];
    messagesEl.innerHTML = "";
    state.sessionId = data.id;
    if (data.scenario && [...scenarioSel.options].some(o => o.value === data.scenario)) {
      state.scenario = data.scenario;
      scenarioSel.value = data.scenario;
    }
    savePrefs();

    const messages = Array.isArray(data.messages) ? data.messages : [];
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
          words: Array.isArray(m.words) ? m.words : [],
        };
        addAssistantMessage(reply);
        state.history.push({ role: "assistant", content: reply.zh });
      }
    });
    if (!messages.length) showIntro();
    scrollToBottom();
    if (!opts.silent) showToast("Session loaded.");
    return true;
  } catch (_) {
    if (!opts.silent) showToast("Could not load session.", true);
    return false;
  }
}

function startNewChat(silent = false) {
  if (state.recording) cancelRecording();
  stopPlayback();
  state.history = [];
  state.sessionId = null;
  savePrefs();
  showIntro();
  if (!silent) showToast("New conversation started.");
}

// ---------------------------------------------------------------------------
// Settings panel
// ---------------------------------------------------------------------------
function syncSettingsVisibility() {
  const llm = setLlmBackend.value;
  groqFields.classList.toggle("hidden", llm !== "groq");
  localFields.classList.toggle("hidden", llm !== "local");
  setTtsNote.textContent = TTS_NOTES[setTtsBackend.value] || "";
}

function groqKeyStateText(s) {
  if (s.groq_key_from_env) return "Using GROQ_API_KEY from your environment (takes priority over any saved key).";
  if (s.groq_api_key_set) return "A key is saved in config.json.";
  return "No key saved yet — get a free key at console.groq.com/keys.";
}

function fillSettingsForm(s) {
  state.server = s;
  setLlmBackend.value = s.llm_backend || "groq";
  setGroqModel.value = s.groq_model || "";
  setGroqKey.value = "";
  setGroqKey.placeholder = s.groq_key_from_env
    ? "Set by GROQ_API_KEY env var"
    : s.groq_api_key_set ? "•••••••• (saved) — type to replace" : "gsk_…";
  setGroqClear.checked = false;
  setGroqKeyState.textContent = groqKeyStateText(s);
  setLlmBaseUrl.value = s.llm_base_url || "";
  setLlmModel.value = s.llm_model || "";
  setAsrBackend.value = s.asr_backend || "sensevoice";
  setWhisperModel.value = s.whisper_model || "small";
  setWhisperLang.value = s.whisper_language || "";
  setTtsBackend.value = s.tts_backend || "neutts";
  setAutoSpeak.checked = state.autoSpeak;
  settingsStatus.textContent = "";
  syncSettingsVisibility();
}

async function openSettingsPanel() {
  const panel = $("#settings-panel");
  showPanel(panel);
  settingsStatus.textContent = "Loading current settings…";
  try {
    const resp = await fetch("/api/settings");
    if (!resp.ok) throw new Error(`settings ${resp.status}`);
    fillSettingsForm(await resp.json());
  } catch (_) {
    settingsStatus.textContent = "Could not load settings from the server.";
    showToast("Could not load settings.", true);
  }
}

async function saveSettingsFromForm() {
  const payload = {
    llm_backend: setLlmBackend.value,
    asr_backend: setAsrBackend.value,
    whisper_model: setWhisperModel.value,
    whisper_language: setWhisperLang.value || null,
    tts_backend: setTtsBackend.value,
  };
  const groqModel = setGroqModel.value.trim();
  if (groqModel) payload.groq_model = groqModel;
  const baseUrl = setLlmBaseUrl.value.trim();
  if (baseUrl) payload.llm_base_url = baseUrl;
  const localModel = setLlmModel.value.trim();
  if (localModel) payload.llm_model = localModel;
  if (setGroqClear.checked) {
    payload.groq_api_key = "";
  } else if (setGroqKey.value.trim()) {
    payload.groq_api_key = setGroqKey.value.trim();
  }

  settingsSave.disabled = true;
  settingsStatus.textContent = "Saving…";
  try {
    const resp = await fetch("/api/settings", {
      method: "PUT",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    });
    if (!resp.ok) throw new Error(await readError(resp, `settings ${resp.status}`));
    const updated = await resp.json();
    state.autoSpeak = setAutoSpeak.checked;
    savePrefs();
    fillSettingsForm(updated);
    applyServerSettings(updated);
    refreshHealth();
    settingsStatus.textContent = "Saved and applied. Models load on first use.";
    showToast("Settings saved.");
  } catch (err) {
    settingsStatus.textContent = `Not saved: ${err.message}`;
    showToast(err.message, true);
  } finally {
    settingsSave.disabled = false;
  }
}

setLlmBackend.addEventListener("change", syncSettingsVisibility);
setTtsBackend.addEventListener("change", syncSettingsVisibility);
settingsSave.addEventListener("click", saveSettingsFromForm);

setTestVoice.addEventListener("click", () => {
  const backend = setTtsBackend.value;
  const voice = backend === "edge" ? state.edgeVoice : backend === "neutts" ? state.ttsVoice : undefined;
  playTts("你好！很高兴认识你。", null, { backend, voice, rate: state.rate });
});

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
document.addEventListener("keydown", (e) => {
  if (e.key === "Escape") hideAllPanels();
});

reviewBtn.addEventListener("click", openReviewPanel);
vocabBtn.addEventListener("click", openVocabPanel);
vocabReviewBtn.addEventListener("click", openReviewPanel);
historyBtn.addEventListener("click", openHistoryPanel);
settingsBtn.addEventListener("click", openSettingsPanel);

// ---------------------------------------------------------------------------
// Controls wiring
// ---------------------------------------------------------------------------
sendBtn.addEventListener("click", () => sendUserText(textInput.value));
textInput.addEventListener("keydown", (e) => {
  if (e.key !== "Enter") return;
  if (e.isComposing || e.keyCode === 229) return;   // IME candidate selection
  sendUserText(textInput.value);
});

scenarioSel.addEventListener("change", () => {
  state.scenario = scenarioSel.value;
  savePrefs();
});

modeSeg.addEventListener("click", (e) => {
  const btn = e.target.closest("button[data-mode]");
  if (!btn) return;
  modeSeg.querySelectorAll("button").forEach(b => b.classList.remove("active"));
  btn.classList.add("active");
  state.mode = btn.dataset.mode;
  savePrefs();
});

maskSeg.addEventListener("click", (e) => {
  const btn = e.target.closest("button[data-mask]");
  if (!btn) return;
  if (btn.dataset.mask === "pinyin") state.hidePinyin = !state.hidePinyin;
  else state.hideEnglish = !state.hideEnglish;
  syncMaskButtons();
  savePrefs();
  applyMaskPrefs();
});

rateSlider.addEventListener("input", () => {
  state.rate = Number(rateSlider.value);
  rateVal.textContent = `${state.rate.toFixed(2)}×`;
  savePrefs();
});

ttsVoiceSel.addEventListener("change", () => {
  if (ttsVoiceSel.disabled || !ttsVoiceSel.value) return;
  if (state.ttsBackend === "edge") {
    state.edgeVoice = ttsVoiceSel.value;
    pushSetting({ edge_voice: state.edgeVoice });
  } else if (state.ttsBackend === "neutts") {
    state.ttsVoice = ttsVoiceSel.value;
    pushSetting({ tts_voice: state.ttsVoice });
  }
});

clearBtn.addEventListener("click", () => startNewChat());

statusbar.addEventListener("click", refreshHealth);

// Some browsers load Mandarin voices asynchronously — warm the list up.
if ("speechSynthesis" in window) {
  try { window.speechSynthesis.getVoices(); } catch (_) {}
}

// ---------------------------------------------------------------------------
// Boot
// ---------------------------------------------------------------------------
(async function boot() {
  loadPrefs();
  await Promise.all([loadServerSettings(), refreshHealth()]);

  let restored = false;
  if (state.sessionId) {
    restored = await loadSession(state.sessionId, { silent: true });
  }
  if (!restored) {
    state.sessionId = null;
    savePrefs();
    showIntro();
  }
  setInterval(refreshHealth, 15000);
})();
