# Mandarin Conversation Trainer — v2

> Forked from [`mandarin-trainer-v1`](https://github.com/Irf2an/mandarin-trainer-v1) — built in 6 hours with Qwen4-35B-A3B on a 6 GB VRAM laptop.
> v2 fixes all known bugs and adds Groq Cloud LLM, NeuTTS Mini-1 TTS, SenseVoice ASR, vocabulary tables, and persistent chat history.

---

## What's new in v2

| Area | v1 | v2 |
|---|---|---|
| **LLM** | Local only (PolyStrata / llama.cpp) | Local + **Groq Cloud** toggle |
| **TTS** | MOSS-TTS-Nano ONNX | **NeuTTS Mini-1** (80 MB, 24 kHz, speed control works) |
| **ASR** | faster-whisper only | **SenseVoice-Small** (15× faster, better Chinese) + whisper fallback |
| **Mic bug** | Greys out after first recording | Fixed |
| **TTS file leak** | WAV files leaked to temp dir forever | Fixed |
| **Send button** | Stays disabled after failed transcription | Fixed |
| **Speed slider** | Silently ignored | Works via NeuTTS `speed` param |
| **Vocabulary** | None | Per-reply word table (汉字 · pínyin · English) |
| **Chat history** | Lost on page refresh | Persistent (SQLite) |
| **Vocabulary bank** | None | Cumulative personal word bank across all sessions |

---

## Setup

```powershell
# 1. Create and activate a virtual environment (recommended)
python -m venv .venv
.venv\Scripts\Activate.ps1

# 2. Install dependencies
pip install -r requirements.txt

# 3. Configure — edit config.json as needed (see table below)
#    For Groq: set GROQ_API_KEY in your environment
#    For local LLM: start PolyStrata / llama.cpp at http://127.0.0.1:8080/v1

# 4. Run
python server.py

# 5. Open http://127.0.0.1:8000
```

### NeuTTS Mini-1 — one-time setup
1. Accept the model license at: https://huggingface.co/neuphonic/neutts-mini-1
2. Run `hf auth login` once (or set `HF_TOKEN` env var)
3. First `python server.py` downloads ~80 MB automatically — then fully offline forever

### SenseVoice — one-time setup
Downloads ~940 MB on first transcription. Run once with internet, then fully offline.

---

## Configuration (`config.json`)

```json
{
  "host": "127.0.0.1",
  "port": 8000,
  "asr_backend": "sensevoice",
  "whisper_model": "small",
  "whisper_language": null,
  "llm_backend": "groq",
  "llm_base_url": "http://127.0.0.1:8080/v1",
  "llm_model": "qwen4-35b-a3b-ora-2",
  "groq_model": "llama-3.3-70b-versatile",
  "tts_backend": "neutts",
  "tts_voice": "wei",
  "tts_rate": 1.0,
  "history_turns": 8
}
```

| Key | Values | Notes |
|---|---|---|
| `asr_backend` | `"sensevoice"` / `"whisper"` | SenseVoice is faster and more accurate for Chinese |
| `llm_backend` | `"groq"` / `"local"` | Groq needs `GROQ_API_KEY` env var |
| `tts_backend` | `"neutts"` / `"moss"` | NeuTTS default; MOSS kept as offline fallback |
| `tts_voice` | `"wei"` / `"mei"` / `"hao"` | Chinese voices in NeuTTS Mini-1 |
| `tts_rate` | `0.5` – `2.0` | 1.0 = normal speed; 0.75 = learner-friendly |
| `groq_model` | any Groq model ID | `llama-3.3-70b-versatile` recommended |

---

## Project layout

```
server.py           FastAPI backend
static/
  index.html        Single-page UI
  app.js            Frontend logic
  style.css         Dark theme, responsive
config.json         Runtime settings
config.example.json Safe reference copy (no secrets)
requirements.txt    Python dependencies
MOSS-TTS-Nano/      Vendored MOSS ONNX engine (TTS fallback)
history.db          SQLite chat history (auto-created on first run, gitignored)
```

---

## Credits

- **LLM (local)**: [Qwen4-35B-A3B](https://huggingface.co/Qwen) by Alibaba Cloud, via [PolyStrata](https://polystrata.dev)
- **LLM (cloud)**: [Groq](https://groq.com) — Llama 3.3 70B
- **ASR**: [SenseVoice-Small](https://github.com/FunAudioLLM/SenseVoice) by Alibaba / [faster-whisper](https://github.com/SYSTRAN/faster-whisper) fallback
- **TTS**: [NeuTTS Mini-1](https://huggingface.co/neuphonic/neutts-mini-1) by Neuphonic / [MOSS-TTS-Nano](https://github.com/OpenMOSS/MOSS-TTS-Nano) fallback
- **Original build**: [OpenCode](https://github.com/sst/opencode) + Qwen4-35B-A3B on RTX 3050 6 GB VRAM
