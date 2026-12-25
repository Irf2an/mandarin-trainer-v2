"""
Language Learner v2 — offline-first Mandarin conversation practice.

Pipeline:
  mic -> SenseVoice / Whisper (ASR)
      -> Groq Cloud / local Qwen LLM
      -> NeuTTS Mini-1 / MOSS-TTS-Nano (TTS)
      -> speaker

New in v2:
  - Groq Cloud LLM backend (fast, free tier)
  - NeuTTS Mini-1 TTS with working speed control
  - SenseVoice-Small ASR (15x faster, better Chinese accuracy)
  - Vocabulary table per reply
  - Persistent SQLite chat history
  - All v1 bugs fixed (mic button, TTS file leak, send button)
"""

import json
import os
import re
import shutil
import sqlite3
import sys
import tempfile
import threading
import uuid
from pathlib import Path

import numpy as np
import requests
from fastapi import BackgroundTasks, FastAPI, File, HTTPException, UploadFile
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

BASE_DIR = Path(__file__).resolve().parent
CONFIG_FILE = BASE_DIR / "config.json"
DB_FILE = BASE_DIR / "history.db"

DEFAULT_CONFIG = {
    "host": "127.0.0.1",
    "port": 8000,
    "asr_backend": "sensevoice",        # sensevoice | whisper
    "whisper_model": "small",
    "whisper_language": None,
    "llm_backend": "groq",              # groq | local
    "llm_base_url": "http://127.0.0.1:8080/v1",
    "llm_model": "qwen4-35b-a3b-ora-2",
    "groq_model": "llama-3.3-70b-versatile",
    "groq_api_key": "",
    "tts_backend": "neutts",            # neutts | moss
    "tts_voice": "wei",                 # wei | mei | hao  (NeuTTS Chinese voices)
    "tts_rate": 1.0,                    # 0.5–2.0; 1.0 = normal
    "history_turns": 8,
}


def load_config() -> dict:
    cfg = dict(DEFAULT_CONFIG)
    if CONFIG_FILE.exists():
        try:
            cfg.update(json.loads(CONFIG_FILE.read_text(encoding="utf-8")))
        except Exception as exc:
            print(f"[warn] could not parse config.json: {exc}")
    # Allow GROQ_API_KEY from environment to override config
    env_key = os.environ.get("GROQ_API_KEY", "")
    if env_key:
        cfg["groq_api_key"] = env_key
    return cfg


CONFIG = load_config()
app = FastAPI(title="Language Learner v2")


# ---------------------------------------------------------------------------
# SQLite history
# ---------------------------------------------------------------------------

def _db() -> sqlite3.Connection:
    conn = sqlite3.connect(str(DB_FILE), check_same_thread=False)
    conn.row_factory = sqlite3.Row
    return conn


def init_db() -> None:
    with _db() as conn:
        conn.executescript("""
            CREATE TABLE IF NOT EXISTS sessions (
                id      TEXT PRIMARY KEY,
                scenario TEXT NOT NULL DEFAULT 'free_talk',
                created_at TEXT NOT NULL DEFAULT (datetime('now'))
            );
            CREATE TABLE IF NOT EXISTS messages (
                id         INTEGER PRIMARY KEY AUTOINCREMENT,
                session_id TEXT NOT NULL,
                role       TEXT NOT NULL,
                content    TEXT NOT NULL,
                zh         TEXT,
                pinyin     TEXT,
                en         TEXT,
                note       TEXT,
                words      TEXT,
                created_at TEXT NOT NULL DEFAULT (datetime('now')),
                FOREIGN KEY (session_id) REFERENCES sessions(id)
            );
            CREATE TABLE IF NOT EXISTS vocabulary (
                id         INTEGER PRIMARY KEY AUTOINCREMENT,
                zh         TEXT NOT NULL,
                pinyin     TEXT NOT NULL,
                en         TEXT NOT NULL,
                seen_count INTEGER NOT NULL DEFAULT 1,
                last_seen  TEXT NOT NULL DEFAULT (datetime('now')),
                UNIQUE(zh)
            );
        """)


init_db()


# ---------------------------------------------------------------------------
# Scenarios
# ---------------------------------------------------------------------------

SCENARIOS = {
    "free_talk":  "Free conversation. Talk about anything: the trip, food, home, weather. Keep it casual.",
    "restaurant": "At a restaurant in China. Practice ordering food, asking prices, requesting the bill, asking for recommendations.",
    "taxi":       "In a taxi or riding public transport. Practice giving addresses, asking directions, asking about price and time.",
    "hotel":      "Checking into a hotel. Practice booking, asking about wifi, breakfast, checkout time, and solving small problems.",
    "shopping":   "Shopping at a market or store. Practice asking prices, bargaining politely, asking colors and sizes.",
    "airport":    "At the airport. Practice check-in, security questions, asking for gates, luggage problems, and boarding.",
    "emergency":  "Emergencies and help: lost phone, feeling sick, pharmacy, police, asking for help from strangers.",
    "directions": "Asking for and giving directions on the street. Practice landmarks, left/right, distance, and transportation.",
}

SYSTEM_PROMPT_TEMPLATE = """You are a friendly, patient Mandarin Chinese conversation partner for a language learner traveling to China.

Current scenario: {scenario}

Coaching mode: {mode_instruction}

Hard rules for every reply:
1. Speak ONLY in simple, natural Mandarin suitable for a beginner. Short sentences, common words, no slang.
2. Never mix in English except inside the translation and note fields.
3. Always end with exactly one short question or prompt to keep the conversation going.
4. Your reply must be valid JSON with exactly these keys:
   {{
     "zh": "your Mandarin reply (with punctuation)",
     "pinyin": "pinyin with tone marks for every character in zh",
     "en": "English translation of zh",
     "note": "one short English coaching tip about the learner's last message — empty string if nothing to correct",
     "words": [
       {{"zh": "汉字", "pinyin": "pīnyīn", "en": "English meaning"}},
       ...
     ]
   }}
   The "words" array should contain 3–6 of the most useful or new vocabulary words from YOUR reply (zh field), chosen to help the learner. Include words the learner is unlikely to know.
"""

MODE_INSTRUCTIONS = {
    "gentle": "Gentle. Be encouraging. Only correct major mistakes that would block understanding.",
    "strict":  "Strict. Point out every mistake: wrong tones, wrong words, awkward phrasing. Suggest the natural way.",
}


# ---------------------------------------------------------------------------
# ASR — SenseVoice (primary) + faster-whisper (fallback)
# ---------------------------------------------------------------------------

_sensevoice_model = None
_sensevoice_lock = threading.Lock()
_sensevoice_error: str | None = None

_whisper_model = None
_whisper_lock = threading.Lock()
_whisper_error: str | None = None


def get_sensevoice():
    global _sensevoice_model, _sensevoice_error
    if _sensevoice_model is not None:
        return _sensevoice_model
    with _sensevoice_lock:
        if _sensevoice_model is not None:
            return _sensevoice_model
        try:
            from funasr import AutoModel
            print("[info] loading SenseVoice-Small (first run downloads ~940 MB)...")
            _sensevoice_model = AutoModel(
                model="iic/SenseVoiceSmall",
                trust_remote_code=True,
                device="cuda" if _cuda_available() else "cpu",
            )
            print("[info] SenseVoice ready")
        except Exception as exc:
            _sensevoice_error = str(exc)
            raise
    return _sensevoice_model


def get_whisper():
    global _whisper_model, _whisper_error
    with _whisper_lock:
        if _whisper_model is None and _whisper_error is None:
            try:
                from faster_whisper import WhisperModel
                print(f"[info] loading whisper '{CONFIG['whisper_model']}'...")
                model = WhisperModel(CONFIG["whisper_model"], device="auto", compute_type="int8")
                try:
                    list(model.transcribe(np.zeros(16000, dtype=np.float32), fp16=False))
                except Exception as exc:
                    print(f"[info] CUDA unavailable ({exc}), falling back to CPU")
                    model = WhisperModel(CONFIG["whisper_model"], device="cpu", compute_type="int8")
                _whisper_model = model
                print("[info] whisper ready")
            except Exception as exc:
                _whisper_error = str(exc)
                raise
        if _whisper_error:
            raise RuntimeError(_whisper_error)
    return _whisper_model


def _cuda_available() -> bool:
    try:
        import torch
        return torch.cuda.is_available()
    except Exception:
        return False


def find_ffmpeg() -> str | None:
    found = shutil.which("ffmpeg")
    if found:
        return found
    try:
        root = Path(os.environ.get("LOCALAPPDATA", "")) / "Microsoft" / "WinGet" / "Packages"
        for pkg in root.glob("Gyan.FFmpeg*"):
            for exe in pkg.glob("**/ffmpeg.exe"):
                return str(exe)
    except OSError:
        pass
    return None


def _decode_audio(path: str, target_sr: int = 16000):
    try:
        from faster_whisper.audio import decode_audio
        return decode_audio(path, sampling_rate=target_sr)
    except TypeError:
        pass
    ffmpeg = find_ffmpeg()
    if not ffmpeg:
        raise RuntimeError("ffmpeg not found — install ffmpeg or fix PyAV")
    import subprocess
    try:
        proc = subprocess.run(
            [ffmpeg, "-hide_banner", "-loglevel", "error",
             "-i", path, "-vn", "-ac", "1", "-ar", str(target_sr), "-f", "f32le", "-"],
            capture_output=True, timeout=120,
        )
    except subprocess.TimeoutExpired:
        raise RuntimeError("audio decoding timed out")
    if proc.returncode != 0:
        detail = proc.stderr.decode("utf-8", "replace").strip()
        raise RuntimeError(f"ffmpeg decode failed: {detail or 'unknown error'}")
    return np.frombuffer(proc.stdout, dtype=np.float32)


def transcribe_sensevoice(audio_path: str) -> dict:
    model = get_sensevoice()
    res = model.generate(
        input=audio_path,
        cache={},
        language="auto",
        use_itn=True,
        batch_size_s=60,
    )
    if not res:
        return {"text": "", "language": "unknown"}
    text = res[0].get("text", "")
    # SenseVoice includes emotion/event tags like <|HAPPY|> — strip them
    text = re.sub(r"<\|[^|]+\|>", "", text).strip()
    return {"text": text, "language": res[0].get("language", "unknown")}


def transcribe_whisper(audio_path: str) -> dict:
    model = get_whisper()
    samples = _decode_audio(audio_path)
    language = CONFIG.get("whisper_language") or None
    segments, info = model.transcribe(
        samples, language=language, beam_size=5,
        vad_filter=True, condition_on_previous_text=False,
    )
    text = "".join(seg.text for seg in segments).strip()
    return {
        "text": text,
        "language": info.language,
        "language_probability": round(info.language_probability, 3),
        "duration": round(info.duration, 2),
    }


# ---------------------------------------------------------------------------
# TTS — NeuTTS Mini-1 (primary) + MOSS-TTS-Nano (fallback)
# ---------------------------------------------------------------------------

_neutts_model = None
_neutts_lock = threading.Lock()
_neutts_error: str | None = None

_MOSS_DIR = BASE_DIR / "MOSS-TTS-Nano"
_moss_runtime = None
_moss_lock = threading.Lock()
_moss_error: str | None = None


def get_neutts():
    global _neutts_model, _neutts_error
    if _neutts_model is not None:
        return _neutts_model
    with _neutts_lock:
        if _neutts_model is not None:
            return _neutts_model
        try:
            from neutts import NeuTTSMini
            print("[info] loading NeuTTS Mini-1 (first run downloads ~80 MB)...")
            _neutts_model = NeuTTSMini()
            print("[info] NeuTTS ready")
        except Exception as exc:
            _neutts_error = f"{type(exc).__name__}: {exc}"
            raise
    return _neutts_model


def get_moss():
    global _moss_runtime, _moss_error
    if _moss_runtime is not None:
        return _moss_runtime
    with _moss_lock:
        if _moss_runtime is not None:
            return _moss_runtime
        try:
            if str(_MOSS_DIR) not in sys.path:
                sys.path.insert(0, str(_MOSS_DIR))
            from onnx_tts_runtime import OnnxTtsRuntime
            _moss_runtime = OnnxTtsRuntime(model_dir=None, thread_count=4)
        except Exception as exc:
            _moss_error = f"{type(exc).__name__}: {exc}"
            raise HTTPException(status_code=503, detail=f"MOSS TTS init failed: {_moss_error}")
    return _moss_runtime


def synthesize(text: str, out_path: Path, backend: str | None = None,
               voice: str | None = None, rate: float | None = None) -> str:
    backend = backend or CONFIG["tts_backend"]
    if backend not in ("neutts", "moss", "auto"):
        backend = "neutts"

    if backend in ("neutts", "auto"):
        try:
            import soundfile as sf
            tts = get_neutts()
            spk = voice or CONFIG.get("tts_voice") or "wei"
            spd = float(rate) if rate is not None else float(CONFIG.get("tts_rate", 1.0))
            wav = tts.infer(text, speaker=spk, language="zh", speed=spd)
            sf.write(str(out_path), wav, tts.sample_rate)
            return "audio/wav"
        except Exception as exc:
            if backend == "neutts":
                raise HTTPException(status_code=503, detail=f"NeuTTS failed: {exc}")
            print(f"[warn] NeuTTS failed ({exc}), falling back to MOSS")

    # MOSS fallback
    moss = get_moss()
    moss_voice = voice or CONFIG.get("tts_voice") or None
    moss.synthesize(
        text=text, voice=moss_voice, output_audio_path=out_path,
        enable_wetext=False, enable_normalize_tts_text=False, seed=42,
    )
    return "audio/wav"


# ---------------------------------------------------------------------------
# LLM — Groq Cloud (primary) + local OpenAI-compatible (fallback)
# ---------------------------------------------------------------------------

def llm_chat_groq(messages: list[dict], model: str | None = None) -> dict:
    api_key = CONFIG.get("groq_api_key") or os.environ.get("GROQ_API_KEY", "")
    if not api_key:
        raise HTTPException(
            status_code=503,
            detail="Groq API key not set. Add GROQ_API_KEY to your environment or config.json.",
        )
    try:
        from groq import Groq
        client = Groq(api_key=api_key)
        resp = client.chat.completions.create(
            model=model or CONFIG["groq_model"],
            messages=messages,
            response_format={"type": "json_object"},
            temperature=0.7,
        )
        content = resp.choices[0].message.content or ""
        return {"content": content, "model": resp.model}
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(status_code=503, detail=f"Groq error: {exc}") from exc


def llm_chat_local(messages: list[dict], model: str | None = None) -> dict:
    url = CONFIG["llm_base_url"].rstrip("/") + "/chat/completions"
    payload = {
        "model": model or CONFIG["llm_model"],
        "messages": messages,
        "response_format": {"type": "json_object"},
        "temperature": 0.7,
    }
    try:
        resp = requests.post(url, json=payload, timeout=180)
    except requests.exceptions.RequestException as exc:
        raise HTTPException(
            status_code=503,
            detail=f"Cannot reach local LLM at {CONFIG['llm_base_url']}. "
                   "Start your local server (PolyStrata, llama.cpp, LM Studio…).",
        ) from exc
    if resp.status_code != 200:
        raise HTTPException(status_code=502, detail=f"LLM error: {resp.text[:300]}")
    data = resp.json()
    choices = data.get("choices") or []
    content = (choices[0].get("message") or {}).get("content", "") if choices else ""
    return {"content": content, "model": data.get("model")}


def llm_chat(messages: list[dict], model: str | None = None,
             backend: str | None = None) -> dict:
    b = backend or CONFIG.get("llm_backend", "groq")
    if b == "groq":
        return llm_chat_groq(messages, model)
    return llm_chat_local(messages, model)


def parse_llm_reply(content: str) -> dict:
    content = content.strip()
    content = re.sub(r"^```(json)?\s*|\s*```$", "", content, flags=re.S).strip()
    try:
        obj = json.loads(content)
        if isinstance(obj, dict):
            words = []
            for w in (obj.get("words") or []):
                if isinstance(w, dict) and w.get("zh"):
                    words.append({
                        "zh": str(w.get("zh", "")).strip(),
                        "pinyin": str(w.get("pinyin", "")).strip(),
                        "en": str(w.get("en", "")).strip(),
                    })
            return {
                "zh":     str(obj.get("zh", "")).strip(),
                "pinyin": str(obj.get("pinyin", "")).strip(),
                "en":     str(obj.get("en", "")).strip(),
                "note":   str(obj.get("note", "")).strip(),
                "words":  words,
            }
    except Exception:
        pass
    return {"zh": content, "pinyin": "", "en": "", "note": "", "words": []}


def _save_vocab(words: list[dict]) -> None:
    if not words:
        return
    with _db() as conn:
        for w in words:
            if not w.get("zh"):
                continue
            conn.execute("""
                INSERT INTO vocabulary (zh, pinyin, en, seen_count, last_seen)
                VALUES (?, ?, ?, 1, datetime('now'))
                ON CONFLICT(zh) DO UPDATE SET
                    seen_count = seen_count + 1,
                    last_seen  = datetime('now'),
                    pinyin     = excluded.pinyin,
                    en         = excluded.en
            """, (w["zh"], w.get("pinyin", ""), w.get("en", "")))


# ---------------------------------------------------------------------------
# Request / response models
# ---------------------------------------------------------------------------

class ChatRequest(BaseModel):
    text: str
    scenario: str = "free_talk"
    mode: str = "gentle"
    history: list[dict] = []
    session_id: str | None = None
    llm_model: str | None = None
    llm_backend: str | None = None


class TtsRequest(BaseModel):
    text: str
    backend: str | None = None
    voice: str | None = None
    rate: float | None = None


class NewSessionRequest(BaseModel):
    scenario: str = "free_talk"


# ---------------------------------------------------------------------------
# API endpoints
# ---------------------------------------------------------------------------

@app.get("/api/health")
def health():
    result = {
        "asr_backend": CONFIG["asr_backend"],
        "whisper_model": CONFIG["whisper_model"],
        "ffmpeg_found": bool(find_ffmpeg()),
        "whisper_loaded": _whisper_model is not None,
        "whisper_error": _whisper_error,
        "sensevoice_loaded": _sensevoice_model is not None,
        "sensevoice_error": _sensevoice_error,
        "tts_backend": CONFIG["tts_backend"],
        "neutts_loaded": _neutts_model is not None,
        "neutts_error": _neutts_error,
        "llm_backend": CONFIG["llm_backend"],
        "llm_model": CONFIG["llm_model"],
        "groq_model": CONFIG["groq_model"],
        "groq_key_set": bool(CONFIG.get("groq_api_key")),
        "llm_reachable": False,
        "llm_models": [],
    }

    # Check MOSS voices (fallback TTS)
    try:
        moss = get_moss()
        result["moss_voices"] = [v.get("voice") for v in moss.list_builtin_voices() if v.get("voice")]
    except Exception:
        result["moss_voices"] = []

    # Check local LLM reachability (even if primary is Groq)
    try:
        resp = requests.get(CONFIG["llm_base_url"].rstrip("/") + "/models", timeout=3)
        if resp.status_code == 200:
            result["llm_reachable"] = True
            result["llm_models"] = [m.get("id") for m in resp.json().get("data", [])]
    except Exception:
        pass

    return result


@app.post("/api/transcribe")
async def transcribe(audio: UploadFile = File(...)):
    data = await audio.read()
    if not data:
        raise HTTPException(status_code=400, detail="Empty audio payload")

    tmp_path = Path(tempfile.gettempdir()) / f"ll_audio_{uuid.uuid4().hex}.webm"
    tmp_path.write_bytes(data)
    try:
        backend = CONFIG.get("asr_backend", "sensevoice")
        if backend == "sensevoice":
            try:
                result = transcribe_sensevoice(str(tmp_path))
            except Exception as exc:
                print(f"[warn] SenseVoice failed ({exc}), falling back to Whisper")
                result = transcribe_whisper(str(tmp_path))
        else:
            result = transcribe_whisper(str(tmp_path))
        return result
    except RuntimeError as exc:
        raise HTTPException(status_code=500, detail=str(exc))
    finally:
        try:
            tmp_path.unlink()
        except OSError:
            pass


@app.post("/api/chat")
def chat(req: ChatRequest):
    scenario_key = req.scenario if req.scenario in SCENARIOS else "free_talk"
    mode = req.mode if req.mode in MODE_INSTRUCTIONS else "gentle"

    system = SYSTEM_PROMPT_TEMPLATE.format(
        scenario=SCENARIOS[scenario_key],
        mode_instruction=MODE_INSTRUCTIONS[mode],
    )

    turns = int(CONFIG.get("history_turns", 8))
    history = [h for h in req.history if h.get("role") in ("user", "assistant")
               and isinstance(h.get("content"), str) and len(h["content"]) <= 2000]
    history = history[-(turns * 2):]

    messages = [{"role": "system", "content": system}]
    messages.extend(history)
    messages.append({"role": "user", "content": req.text[:2000]})

    result = llm_chat(messages, model=req.llm_model, backend=req.llm_backend)
    parsed = parse_llm_reply(result["content"])
    parsed["model"] = result["model"]

    # Persist to DB if session_id provided
    if req.session_id:
        try:
            with _db() as conn:
                # Ensure session exists
                conn.execute(
                    "INSERT OR IGNORE INTO sessions (id, scenario) VALUES (?, ?)",
                    (req.session_id, scenario_key),
                )
                # Save user message
                conn.execute(
                    "INSERT INTO messages (session_id, role, content) VALUES (?, 'user', ?)",
                    (req.session_id, req.text),
                )
                # Save assistant reply
                conn.execute(
                    """INSERT INTO messages
                       (session_id, role, content, zh, pinyin, en, note, words)
                       VALUES (?, 'assistant', ?, ?, ?, ?, ?, ?)""",
                    (req.session_id, parsed["zh"], parsed["zh"],
                     parsed["pinyin"], parsed["en"], parsed["note"],
                     json.dumps(parsed["words"], ensure_ascii=False)),
                )
        except Exception as exc:
            print(f"[warn] could not save to history DB: {exc}")

    # Persist vocab words
    _save_vocab(parsed.get("words", []))

    return parsed


@app.post("/api/tts")
def tts(req: TtsRequest, background_tasks: BackgroundTasks):
    text = req.text.strip()
    if not text:
        raise HTTPException(status_code=400, detail="Empty text for TTS")
    out_path = Path(tempfile.gettempdir()) / f"ll_tts_{uuid.uuid4().hex}.wav"
    try:
        content_type = synthesize(text, out_path,
                                   backend=req.backend,
                                   voice=req.voice,
                                   rate=req.rate)
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"TTS failed: {exc}")
    if not out_path.exists():
        raise HTTPException(status_code=500, detail="TTS produced no audio file")
    # FIX: delete temp file after streaming (was leaked in v1)
    background_tasks.add_task(out_path.unlink, missing_ok=True)
    return FileResponse(str(out_path), media_type=content_type,
                        background=background_tasks)


# ---------------------------------------------------------------------------
# History API
# ---------------------------------------------------------------------------

@app.post("/api/sessions")
def create_session(req: NewSessionRequest):
    session_id = str(uuid.uuid4())
    with _db() as conn:
        conn.execute(
            "INSERT INTO sessions (id, scenario) VALUES (?, ?)",
            (session_id, req.scenario),
        )
    return {"session_id": session_id}


@app.get("/api/sessions")
def list_sessions():
    with _db() as conn:
        rows = conn.execute(
            "SELECT id, scenario, created_at FROM sessions ORDER BY created_at DESC LIMIT 50"
        ).fetchall()
    return [dict(r) for r in rows]


@app.get("/api/sessions/{session_id}/messages")
def get_session_messages(session_id: str):
    with _db() as conn:
        rows = conn.execute(
            """SELECT role, content, zh, pinyin, en, note, words, created_at
               FROM messages WHERE session_id = ? ORDER BY id""",
            (session_id,),
        ).fetchall()
    result = []
    for r in rows:
        d = dict(r)
        if d.get("words"):
            try:
                d["words"] = json.loads(d["words"])
            except Exception:
                d["words"] = []
        result.append(d)
    return result


@app.get("/api/vocabulary")
def get_vocabulary(limit: int = 200):
    with _db() as conn:
        rows = conn.execute(
            """SELECT zh, pinyin, en, seen_count, last_seen
               FROM vocabulary ORDER BY seen_count DESC, last_seen DESC LIMIT ?""",
            (limit,),
        ).fetchall()
    return [dict(r) for r in rows]


# ---------------------------------------------------------------------------
# Static UI
# ---------------------------------------------------------------------------

app.mount("/", StaticFiles(directory=str(BASE_DIR / "static"), html=True), name="static")


if __name__ == "__main__":
    import uvicorn

    print("=" * 60)
    print("Language Learner v2")
    print(f"  open  http://{CONFIG['host']}:{CONFIG['port']}")
    print(f"  LLM   {CONFIG['llm_backend']} / {CONFIG.get('groq_model') if CONFIG['llm_backend']=='groq' else CONFIG['llm_model']}")
    print(f"  ASR   {CONFIG['asr_backend']}")
    print(f"  TTS   {CONFIG['tts_backend']} / voice={CONFIG['tts_voice']} rate={CONFIG['tts_rate']}")
    print("=" * 60)
    uvicorn.run(app, host=CONFIG["host"], port=int(CONFIG["port"]))
