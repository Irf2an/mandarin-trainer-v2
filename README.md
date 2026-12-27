# Mandarin Conversation Trainer — v2

A local-first web app for practising spoken Mandarin. Talk into your mic (or type), and a patient
Chinese tutor replies in simple Mandarin with pinyin, English translation, a coaching tip, and a
vocabulary table — then speaks the reply aloud. Conversations and your growing word bank are saved
locally in SQLite.

> Forked from [`mandarin-trainer-v1`](https://github.com/Irf2an/mandarin-trainer-v1), built in 6 hours
> with Qwen4-35B-A3B on a 6 GB VRAM laptop.

---

## What's new in Phase 2 (v2.2)

- **Server-side pinyin** — tone marks now come from `pypinyin` instead of the LLM, so replies and
  vocabulary words always have correct tones and polyphones (e.g. 银行 → yín háng, 绿色 → lǜ sè).
  Older saved messages are corrected too when you load them.
- **Self-test mode** — **Hide for self-test: Pīnyīn / English** blurs pinyin and/or English in
  replies, word tables and the vocabulary bank. Click any blurred line (or Tab + Enter) to peek
  at it.
- **Slow replay** — every reply has **🐢 Slow** next to **🔊 Replay**: 0.6× slowdown (never slower
  than your own speed setting), with pitch preserved.
- **Vocabulary review with spaced repetition** — **🃏 Review** shows flashcards from your word
  bank. Hear the word, reveal pinyin + English, then rate **Again** (comes back later this
  session, and due again in 10 minutes) or **Know** (next review in 1 → 3 → 7 → 14 → 30 → 60 →
  120 → 180 days). Progress is stored in `history.db`; due words are gently recycled into the
  chat prompt.
- **Export** — the Vocab panel has **⬇ CSV** (spreadsheet with seen counts and review dates) and
  **⬇ Anki TSV** (Hanzi / Pinyin / English, ready for Anki's text import).

---

## What's new in v2.1

- **Settings panel** — configure LLM, speech recognition, and voice output from the UI. Saved to
  `config.json` and applied immediately (no restart needed).
- **Simpler, better voice output** — dropped MOSS TTS. Now: **NeuTTS Mini-1** (local, default),
  **Edge TTS** (optional online, most natural Mandarin), and the **browser's built-in voice**
  (zero-install fallback that kicks in automatically if server TTS fails).
- **Fixed NeuTTS** — `neutts` 2.x no longer takes a `speed` argument; speed is now applied at
  playback time. Audio responses are cached so replays are instant.
- **One-click launcher** — `start.bat` creates a Python 3.12 environment, installs dependencies once,
  starts the server, and opens your browser. A `start-lite.bat` skips the heavy speech-recognition
  downloads. If port 8000 is busy it opens the next free port (or focuses the instance already running).
- **Conversation survives page refresh** — your last session is restored automatically.
- **History improvements** — sessions show a preview and turn count; empty sessions are hidden;
  sessions can be deleted; loading a session restores its scenario.
- **Reliability & safety fixes** — failed turns no longer corrupt the chat history sent to the LLM
  (and the current message is no longer sent twice), recording now shows a timer, stops at 60 s,
  stops TTS playback, can be cancelled by "New chat", and supports non-WebM browsers; uploads are
  size-limited; model output is rendered as plain text (no HTML injection); sessions/scenarios are
  validated; database connections are closed properly; health checks no longer load models.
- **Lighter install** — `requirements-lite.txt` for typing + LLM + TTS without torch/funasr.

---

## Quick start (Windows)

**Requirements:** Python **3.12** recommended (3.10–3.13 supported). Get it from
<https://www.python.org/downloads/> and tick **"Add python.exe to PATH"** during setup.

1. Double-click **`start.bat`**.
   - First run creates `.venv`, installs dependencies, and starts the app at
     <http://127.0.0.1:8000> (your browser opens automatically).
   - First run of the full install downloads a few GB of Python packages (torch etc.) — later starts
     are immediate.
2. Open **⚙️ Settings** in the app and pick your AI provider (Groq API key or a local LLM server).
3. Start chatting! The status bar under the header shows what's ready and what still needs setup.

**Lightweight mode:** double-click **`start-lite.bat`** (or run `start.bat lite`). This skips
torch/funasr/faster-whisper: you can type to chat and hear replies with any voice backend, but
voice input shows *"not installed (lite mode)"*. Good for trying the app quickly or on a slow connection.

**After pulling updates:** run `start.bat update` (or `start.bat lite update`) to refresh dependencies.

### Manual start (any OS)

```powershell
python -m venv .venv
.venv\Scripts\Activate.ps1          # mac/linux: source .venv/bin/activate
pip install -r requirements.txt     # or requirements-lite.txt
python server.py                    # add --no-browser to skip auto-opening the browser
```

The server picks a free port automatically if the configured port is taken. Running `python server.py`
while an instance is already up just opens the running app.

### One-time model downloads (on first use)

| Feature | Model | Size | Notes |
|---|---|---|---|
| Voice input | SenseVoice Small (default) | ~940 MB | downloads on first transcription, then offline |
| Voice input (fallback) | Whisper (`small` default) | 75–500 MB | downloads on first transcription |
| Local voice output | NeuTTS Mini-1 | ~80 MB | requires accepting the license + `hf auth login` (or `HF_TOKEN`) once |
| Online voice output | — | — | Edge TTS needs internet, no download |

Nothing loads until you actually use a feature, so the app starts instantly. The first request with a
model can take a while — watch the server console for progress.

---

## Configuring in the app (⚙️ Settings)

All settings are written to `config.json` (gitignored) and apply without restarting.

### 🤖 AI conversation partner

| Provider | What you need |
|---|---|
| **Groq Cloud** | Free API key from <https://console.groq.com/keys>, pasted into Settings. `GROQ_API_KEY` in your environment also works (takes priority). Model defaults to `llama-3.3-70b-versatile`. |
| **Local server** | Any OpenAI-compatible server — llama.cpp, LM Studio, Ollama (OpenAI endpoint), PolyStrata. Set its base URL (e.g. `http://127.0.0.1:8080/v1`) and the model id it reports. |

### 🎤 Speech recognition (your voice)

| Engine | Notes |
|---|---|
| **SenseVoice Small** (default) | Faster and more accurate for Chinese. Runs on CUDA if available, else CPU. Falls back to Whisper if it errors. |
| **Whisper** | `tiny` / `base` / `small` / `medium` / `large-v3`; language can be auto-detected or forced to `zh` / `en`. |

### 🔊 Voice output (tutor's voice)

| Engine | Local? | Quality | Setup |
|---|---|---|---|
| **NeuTTS Mini-1** (default) | Yes — CPU, offline after download | Good, 3 Mandarin voices (Wei, Mei, Hao) | Accept terms at <https://huggingface.co/neuphonic/neutts-mini-1>, then run `pip install -U "huggingface_hub[cli]"` and `hf auth login` (or set `HF_TOKEN`). |
| **Edge TTS** | No — needs internet | Best / most natural Mandarin, 6 voices | Already included (`edge-tts`). Also supports natural speed changes. |
| **Browser voice** | Yes — zero install | Depends on your OS/browser voices | Nothing. Uses `speechSynthesis` with a `zh-CN` voice. |

If the selected server engine fails, replies automatically fall back to the browser voice and a
toast explains why — so you're never left without audio. (A test tone is in Settings → **Test voice**.)

**Want an even better local Chinese voice later?** The best drop-in candidate is **Kokoro**
(`kokoro-onnx` with its Chinese voices, ~330 MB, much more natural prosody than most small local
models) — easy to add as another backend later. **CosyVoice 2** has the highest local quality but is
heavy and GPU-oriented. **MeloTTS** is another lightweight option. For pure ease of use, Edge TTS is
the best-sounding choice today; NeuTTS is the best fully offline default.

### Other settings

- **Speed slider** (0.5×–2.0×): Edge TTS adjusts rate natively; NeuTTS and browser voices use playback
  rate (pitch is preserved).
- **Voice menu** next to the slider: lists voices for the currently selected engine.
- **Speak new replies automatically** (Settings): turn off if you prefer to press 🔊 Replay.
- **Coaching mode**: *Gentle* (encouraging, only major corrections) or *Strict* (points out every mistake).
- **Scenarios**: free talk, restaurant, taxi, hotel, shopping, airport, emergency, directions.

---

## Using the app

- **Talk** — press the mic, speak, press again to stop (auto-stops at 60 s, shows a timer). Starting a
  recording stops any tutor audio that is playing.
- **Type** — press Enter to send (IME-safe for Chinese input).
- **History** — every conversation is saved. Reloading the page restores your current session; the
  History panel lists past sessions with a preview, turn count, **Load** and **Delete**.
- **Vocab** — words the tutor highlighted accumulate in a personal word bank with a seen count.
  Click any Chinese word to hear just that word; **⬇ CSV** / **⬇ Anki TSV** export the bank.
- **Review** — spaced-repetition flashcards from your word bank. **Show answer** reveals pinyin and
  English and speaks the word; rate **Again** (key `1`) or **Know** (key `2`), `Space` reveals.
  New words are due immediately; "Know" schedules 1, 3, 7, 14, 30, 60, 120, then 180 days.
- **Self-test** — toggle **Hide for self-test: Pīnyīn / English** to blur those lines; click a
  blurred line (or Tab + Enter) to peek. The setting is remembered per browser.
- **Slow replay** — **🐢 Slow** replays a reply at 0.6× (or your slider speed if that is slower).
- **New chat** — starts a fresh conversation (the scenario and coaching mode you picked are kept).
- **Keyboard** — `Esc` closes any side panel.
- **Privacy** — everything except Groq LLM and Edge TTS stays on your machine. `history.db` and
  `config.json` live in the project folder, are gitignored, and never leave your computer. NeuTTS
  telemetry is disabled.

---

## Configuration reference (`config.json`)

`config.json` is created/updated by the Settings panel; `config.example.json` shows the full shape.
The host/port keys are read at startup; everything else can change live.

| Key | Values | Notes |
|---|---|---|
| `host` / `port` | `"127.0.0.1"` / `8000` | restart to change; a busy port is auto-skipped |
| `llm_backend` | `"groq"` / `"local"` | provider |
| `groq_model` | any Groq model id | default `llama-3.3-70b-versatile` |
| `groq_api_key` | string | leave empty and use `GROQ_API_KEY` env var if you prefer |
| `llm_base_url` / `llm_model` | URL / string | for `local` provider |
| `asr_backend` | `"sensevoice"` / `"whisper"` | speech recognition engine |
| `whisper_model` | `"tiny"` … `"large-v3"` | Whisper size |
| `whisper_language` | `null` / `"zh"` / `"en"` … | `null` = auto detect |
| `tts_backend` | `"neutts"` / `"edge"` / `"browser"` | voice output engine |
| `tts_voice` | `"wei"` / `"mei"` / `"hao"` | NeuTTS voice |
| `edge_voice` | `"xiaoxiao"` / `"xiaoyi"` / `"yunxi"` / `"yunjian"` / `"yunyang"` / `"xiaobei"` | Edge TTS voice |
| `tts_rate` | `0.5`–`2.0` | default speed for API callers; the UI slider is saved per browser |
| `history_turns` | `1`–`30` | how many past turns are sent to the LLM |

---

## Troubleshooting

| Symptom | Fix |
|---|---|
| Status bar: **Groq key not set** | Open ⚙️ Settings → paste a key from <https://console.groq.com/keys> → Save & apply. |
| Status bar: **local LLM not running** | Start llama.cpp / LM Studio / PolyStrata and check the URL in Settings; the model id must match what the server reports. |
| **NeuTTS failed … needs your Hugging Face account** | Accept the license at <https://huggingface.co/neuphonic/neutts-mini-1>, run `pip install -U "huggingface_hub[cli]"` then `hf auth login` (or set `HF_TOKEN`). Meanwhile switch Voice output to **Edge TTS** or **Browser** — or do nothing, because replies fall back to the browser voice automatically. |
| **Edge TTS failed** | It needs internet. The app falls back to the browser voice; check your connection or use NeuTTS/Browser. |
| Voice input says **not installed (lite mode)** | You started with lite requirements. Run `start.bat` (full) once to install `funasr`/`faster-whisper`/`torch`. |
| **Microphone access was blocked** | Allow mic permission for `http://127.0.0.1:8000` in your browser's site settings. |
| Recording sounds cut off / nothing heard | Keep the recording under 60 s; speak within a few seconds of pressing Talk; check the OS input device. |
| First voice input after launch sits on **Listening** for 10–20 s | SenseVoice is loading into memory (one-time ~940 MB download on the very first run). The status bar stays responsive; later turns transcribe in under a second. |
| ffmpeg is not installed | Not needed — recordings (WebM/Opus, OGG, MP4) are decoded by PyAV, which ships with `faster-whisper`. |
| Port 8000 already in use | Nothing to do — the launcher uses 8001, 8002… automatically, or focuses the app if it's already running. |
| Python not found / wrong version | Install Python 3.12 from python.org with "Add to PATH", then delete the `.venv` folder and run `start.bat` again. |
| Full install fails on a slow/offline connection | Use `start-lite.bat`; you can still type + use Groq/local LLM + all TTS engines. |
| Pinyin looks wrong / missing after updating | Run `start.bat update` (or `start.bat lite update`) once so `pypinyin` is installed; until then the app falls back to the LLM's pinyin. |
| Voice dropdown is empty / shows "System voice" | That's expected for Browser and Edge/NeuTTS choices — pick a different engine in Settings if the system has no Mandarin voice. |

---

## Project layout

```
server.py               FastAPI backend (API, config, SQLite, ASR, TTS, LLM)
static/
  index.html            Single-page UI
  app.js                Frontend logic
  style.css             Dark theme, responsive
start.bat               One-click launcher (full install)
start-lite.bat          Launcher without speech-recognition models
requirements.txt        Full Python dependencies (includes lite)
requirements-lite.txt   Core app + LLM clients + TTS (no ASR/torch)
config.example.json     Reference config (no secrets)
config.json             Your runtime settings (auto-created, gitignored)
history.db              SQLite chat history + vocabulary (auto-created, gitignored)
.venv/                  Local Python 3.12 environment created by the launcher (gitignored)
```

---

## Credits

- **Pinyin**: [pypinyin](https://github.com/mozillazg/python-pinyin) — deterministic tone marks
- **LLM (cloud)**: [Groq](https://groq.com) — Llama 3.3 70B (configurable)
- **LLM (local)**: any OpenAI-compatible server (llama.cpp, LM Studio, PolyStrata, …)
- **ASR**: [SenseVoice-Small](https://github.com/FunAudioLLM/SenseVoice) / [faster-whisper](https://github.com/SYSTRAN/faster-whisper) fallback
- **TTS**: [NeuTTS Mini-1](https://huggingface.co/neuphonic/neutts-mini-1) by Neuphonic (local) / [Edge TTS](https://github.com/rany2/edge-tts) voices (optional online) / browser Web Speech API
- **Original build**: [OpenCode](https://github.com/sst/opencode) + Qwen4-35B-A3B on an RTX 3050 6 GB VRAM laptop
