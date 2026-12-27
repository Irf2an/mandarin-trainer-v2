"""
Language Learner v2 — offline-first Mandarin conversation practice.

Pipeline:
  mic -> SenseVoice / Whisper (ASR)
      -> Groq Cloud / local LLM
      -> NeuTTS Mini-1 / Edge TTS / browser voice (TTS)
      -> speaker

v2.1 (phase 1 polish):
  - Settings API (edit config from the UI; applies without restart)
  - Removed MOSS TTS; NeuTTS Mini-1 (local) + Edge TTS (optional online)
  - Fixed NeuTTS call (no speed kwarg in neutts 2.x) + audio caching
  - Health check no longer loads models
  - Safer uploads, validated scenarios/sessions, closed DB connections
  - Session summaries + delete, graceful fallbacks and clearer errors

v2.2 (phase 2 — close the learning loop):
  - Server-side pinyin via pypinyin (overrides LLM tones in replies, history, vocab)
  - Vocabulary review API with spaced repetition (Again / Know, due dates in SQLite)
  - CSV + Anki TSV export of the word bank
  - Due words gently recycled into the chat prompt
"""

import asyncio
import csv
import importlib.util
import io
import json
import os
import re
import shutil
import socket
import sqlite3
import sys
import tempfile
import threading
import time
import uuid
import webbrowser
from contextlib import contextmanager
from pathlib import Path

import numpy as np
import requests
from fastapi import FastAPI, File, HTTPException, UploadFile
from fastapi.responses import Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

BASE_DIR = Path(__file__).resolve().parent
CONFIG_FILE = BASE_DIR / "config.json"
DB_FILE = BASE_DIR / "history.db"

MAX_AUDIO_BYTES = 25 * 1024 * 1024
MAX_TTS_CHARS = 500

NEUTTS_VOICES = {
    "wei": "Wei (male)",
    "mei": "Mei (female)",
    "hao": "Hao (male)",
}

# key -> Microsoft Edge neural voice id (Mainland Mandarin unless noted)
EDGE_VOICES = {
    "xiaoxiao": "zh-CN-XiaoxiaoNeural",
    "xiaoyi": "zh-CN-XiaoyiNeural",
    "yunxi": "zh-CN-YunxiNeural",
    "yunjian": "zh-CN-YunjianNeural",
    "yunyang": "zh-CN-YunyangNeural",
    "xiaobei": "zh-CN-liaoning-XiaobeiNeural",
}

WHISPER_MODELS = ["tiny", "base", "small", "medium", "large-v3"]

DEFAULT_CONFIG = {
    "host": "127.0.0.1",
    "port": 8000,
    "asr_backend": "sensevoice",        # sensevoice | whisper
    "whisper_model": "small",
    "whisper_language": None,           # None = auto detect
    "llm_backend": "groq",              # groq | local
    "llm_base_url": "http://127.0.0.1:8080/v1",
    "llm_model": "qwen4-35b-a3b-ora-2",
    "groq_model": "llama-3.3-70b-versatile",
    "groq_api_key": "",
    "tts_backend": "neutts",            # neutts | edge | browser
    "tts_voice": "wei",                 # NeuTTS voice: wei | mei | hao
    "edge_voice": "xiaoxiao",           # Edge TTS voice key
    "tts_rate": 1.0,                    # 0.5–2.0; 1.0 = normal
    "history_turns": 8,
}


# ---------------------------------------------------------------------------
# Config (loaded once, mutated through the settings API)
# ---------------------------------------------------------------------------

_config_lock = threading.Lock()


def load_config() -> dict:
    cfg = dict(DEFAULT_CONFIG)
    if CONFIG_FILE.exists():
        try:
            data = json.loads(CONFIG_FILE.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                cfg.update({k: v for k, v in data.items() if k in DEFAULT_CONFIG})
        except Exception as exc:
            print(f"[warn] could not parse config.json: {exc}")
    return cfg


def save_config_file(cfg: dict) -> None:
    data = {k: cfg.get(k, DEFAULT_CONFIG[k]) for k in DEFAULT_CONFIG}
    CONFIG_FILE.write_text(
        json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )


def _clamp_rate(value) -> float:
    try:
        rate = float(value)
    except (TypeError, ValueError):
        return 1.0
    return round(min(2.0, max(0.5, rate)), 2)


def _groq_api_key() -> str:
    return os.environ.get("GROQ_API_KEY", "") or str(CONFIG.get("groq_api_key") or "")


def public_settings() -> dict:
    out = {k: CONFIG.get(k) for k in DEFAULT_CONFIG if k != "groq_api_key"}
    out["groq_api_key_set"] = bool(_groq_api_key())
    out["groq_key_from_env"] = bool(os.environ.get("GROQ_API_KEY", ""))
    return out


def _module_available(name: str) -> bool:
    try:
        return importlib.util.find_spec(name) is not None
    except (ImportError, ValueError):
        return False


CONFIG = load_config()
app = FastAPI(title="Language Learner v2")


# ---------------------------------------------------------------------------
# Pinyin — deterministic tone marks via pypinyin (never trust the LLM's tones)
# ---------------------------------------------------------------------------

_HAN_RE = re.compile(r"[\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff]")
_HAN_RUN_RE = re.compile(r"[\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff]+")
_PINYIN_PUNCT = {
    "，": ",", "。": ".", "！": "!", "？": "?", "：": ":", "；": ";", "、": ",",
    "（": "(", "）": ")", "【": "[", "】": "]", "“": '"', "”": '"',
    "‘": "'", "’": "'", "…": "...", "～": "~",
}
_CLOSING_PUNCT = set(".,!?;:)]}\"'…—")


def _append_pinyin_raw(out: str, raw: str) -> str:
    """Append non-Han text (punctuation, numbers, Latin words) with tidy spacing."""
    i, n = 0, len(raw)
    while i < n:
        ch = raw[i]
        if ch.isspace():
            i += 1
            continue
        mapped = _PINYIN_PUNCT.get(ch, ch)
        if mapped[0] in _CLOSING_PUNCT:
            # Punctuation sticks to the previous word: "nǐ hǎo, " not "nǐ hǎo , ".
            out = out.rstrip(" ") + mapped
            i += 1
            continue
        # Keep a run of letters/digits together (e.g. "Hello", "123").
        start = i
        while i < n:
            m = _PINYIN_PUNCT.get(raw[i], raw[i])
            if raw[i].isspace() or m[0] in _CLOSING_PUNCT:
                break
            i += 1
        word = "".join(_PINYIN_PUNCT.get(c, c) for c in raw[start:i])
        if out and out[-1] not in " ([{":
            out += " "
        out += word
    return out


def pinyin_for_sentence(text: str) -> str:
    """Tone-marked pinyin for Chinese text, with ASCII punctuation and sentence caps.

    Returns "" when pypinyin is unavailable or the text has no Han characters, so
    callers can fall back to whatever pinyin the LLM supplied.
    """
    text = (text or "").strip()
    if not text or not _HAN_RE.search(text) or not _module_available("pypinyin"):
        return ""
    try:
        from pypinyin import Style, lazy_pinyin
    except Exception:
        return ""

    out = ""
    pos = 0
    for m in _HAN_RUN_RE.finditer(text):
        out = _append_pinyin_raw(out, text[pos:m.start()])
        for syl in lazy_pinyin(m.group(0), style=Style.TONE):
            syl = (syl or "").strip()
            if not syl:
                continue
            if out and not out.endswith(" ") and out[-1] not in " ([{":
                out += " "
            out += syl
        pos = m.end()
    out = _append_pinyin_raw(out, text[pos:])
    out = re.sub(r"\s+", " ", out).strip()
    # Capitalise the first letter of each sentence: "nǐ hǎo! huān yíng" -> "Nǐ hǎo! Huān yíng"
    out = re.sub(r"(^|[.!?]\s+)([a-zü])", lambda m: m.group(1) + m.group(2).upper(), out)
    return out


def pinyin_for_word(text: str) -> str:
    """Un-capped pinyin for a single vocabulary word, e.g. 欢迎 -> 'huān yíng'."""
    out = pinyin_for_sentence(text)
    return (out[0].lower() + out[1:]) if out else ""


# ---------------------------------------------------------------------------
# SQLite history
# ---------------------------------------------------------------------------

@contextmanager
def db():
    conn = sqlite3.connect(str(DB_FILE), check_same_thread=False, timeout=15)
    conn.row_factory = sqlite3.Row
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def init_db() -> None:
    with db() as conn:
        try:
            conn.execute("PRAGMA journal_mode=WAL")
        except sqlite3.DatabaseError:
            pass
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
                id            INTEGER PRIMARY KEY AUTOINCREMENT,
                zh            TEXT NOT NULL,
                pinyin        TEXT NOT NULL,
                en            TEXT NOT NULL,
                seen_count    INTEGER NOT NULL DEFAULT 1,
                last_seen     TEXT NOT NULL DEFAULT (datetime('now')),
                reps          INTEGER NOT NULL DEFAULT 0,
                lapses        INTEGER NOT NULL DEFAULT 0,
                interval_days REAL NOT NULL DEFAULT 0,
                due_at        TEXT,
                UNIQUE(zh)
            );
        """)
        # Forward-migrate word banks created before spaced-repetition review existed.
        cols = {r[1] for r in conn.execute("PRAGMA table_info(vocabulary)")}
        for col, ddl in (
            ("reps", "INTEGER NOT NULL DEFAULT 0"),
            ("lapses", "INTEGER NOT NULL DEFAULT 0"),
            ("interval_days", "REAL NOT NULL DEFAULT 0"),
            ("due_at", "TEXT"),
        ):
            if col not in cols:
                conn.execute(f"ALTER TABLE vocabulary ADD COLUMN {col} {ddl}")


init_db()


# ---------------------------------------------------------------------------
# Scenarios & prompts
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
_sensevoice_infer_lock = threading.Lock()
_sensevoice_error: str | None = None

_whisper_model = None
_whisper_lock = threading.Lock()
_whisper_infer_lock = threading.Lock()
_whisper_error: str | None = None


def _cuda_available() -> bool:
    try:
        import torch
        return torch.cuda.is_available()
    except Exception:
        return False


def get_sensevoice():
    global _sensevoice_model, _sensevoice_error
    if _sensevoice_model is not None:
        return _sensevoice_model
    with _sensevoice_lock:
        if _sensevoice_model is not None:
            return _sensevoice_model
        if not _module_available("funasr"):
            raise RuntimeError("funasr is not installed (lite mode)")
        try:
            from funasr import AutoModel
            print("[info] loading SenseVoice-Small (first run downloads ~940 MB)...")
            _sensevoice_model = AutoModel(
                model="iic/SenseVoiceSmall",
                trust_remote_code=True,
                device="cuda" if _cuda_available() else "cpu",
                disable_update=True,
            )
            _sensevoice_error = None
            print("[info] SenseVoice ready")
        except Exception as exc:
            _sensevoice_error = f"{type(exc).__name__}: {exc}"
            raise RuntimeError(_sensevoice_error) from exc
    return _sensevoice_model


def get_whisper():
    global _whisper_model, _whisper_error
    if _whisper_model is not None:
        return _whisper_model
    with _whisper_lock:
        if _whisper_model is not None:
            return _whisper_model
        if not _module_available("faster_whisper"):
            raise RuntimeError("faster-whisper is not installed (lite mode)")
        try:
            from faster_whisper import WhisperModel
            size = CONFIG["whisper_model"]
            device = "cuda" if _cuda_available() else "cpu"
            print(f"[info] loading whisper '{size}' on {device}...")
            model = WhisperModel(size, device=device, compute_type="int8")
            if device == "cuda":
                try:
                    # Probe CUDA with a valid call: ctranslate2 may lack cuDNN/cuBLAS.
                    list(model.transcribe(np.zeros(16000, dtype=np.float32), beam_size=1))
                except Exception as exc:
                    print(f"[info] CUDA Whisper unavailable ({exc}), falling back to CPU")
                    model = WhisperModel(size, device="cpu", compute_type="int8")
            _whisper_model = model
            _whisper_error = None
            print("[info] whisper ready")
        except Exception as exc:
            # NOTE: do not latch this error — the next request may retry (e.g. after install)
            _whisper_error = f"{type(exc).__name__}: {exc}"
            raise RuntimeError(_whisper_error) from exc
    return _whisper_model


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


def _decode_audio(path: str, target_sr: int = 16000) -> np.ndarray:
    """Decode any browser recording (WebM/Opus, OGG, MP4, WAV, MP3) to 16 kHz mono float32.

    PyAV (bundled with faster-whisper) does the decoding, so no system ffmpeg is needed.
    We deliberately avoid faster_whisper.audio.decode_audio: its `metadata_errors` kwarg
    was removed in PyAV 19, which made it fail with TypeError. soundfile and the ffmpeg
    CLI remain as fallbacks.
    """
    errors: list[str] = []

    def _collect(out, chunks: list) -> None:
        if out is None:
            return
        if isinstance(out, (list, tuple)):
            for item in out:
                _collect(item, chunks)
        else:
            chunks.append(out.to_ndarray().reshape(-1).astype(np.float32, copy=False))

    # 1. PyAV (no external binaries needed)
    try:
        import av
        resampler = av.audio.resampler.AudioResampler(format="flt", layout="mono", rate=target_sr)
        chunks: list[np.ndarray] = []
        with av.open(path, mode="r") as container:
            if not container.streams.audio:
                raise RuntimeError("no audio stream")
            for frame in container.decode(audio=0):
                _collect(resampler.resample(frame), chunks)
        _collect(resampler.resample(None), chunks)
        if not chunks:
            raise RuntimeError("no audio frames decoded")
        samples = np.concatenate(chunks).astype(np.float32, copy=False)
        if samples.size:
            return samples
        raise RuntimeError("no audio frames decoded")
    except Exception as exc:
        errors.append(f"PyAV: {exc}")

    # 2. soundfile (WAV/FLAC/OGG/MP3 via libsndfile)
    try:
        import soundfile as sf
        data, sr = sf.read(path, dtype="float32", always_2d=True)
        mono = data.mean(axis=1).astype(np.float32, copy=False)
        if mono.size:
            if sr != target_sr:
                n_out = max(1, int(round(mono.size * target_sr / sr)))
                mono = np.interp(
                    np.linspace(0, mono.size - 1, n_out), np.arange(mono.size), mono
                ).astype(np.float32)
            return mono
        raise RuntimeError("no audio frames decoded")
    except Exception as exc:
        errors.append(f"soundfile: {exc}")

    # 3. ffmpeg CLI if it happens to be installed
    ffmpeg = find_ffmpeg()
    if ffmpeg:
        import subprocess
        try:
            proc = subprocess.run(
                [ffmpeg, "-hide_banner", "-loglevel", "error",
                 "-i", path, "-vn", "-ac", "1", "-ar", str(target_sr), "-f", "f32le", "-"],
                capture_output=True, timeout=120,
            )
            if proc.returncode == 0 and proc.stdout:
                return np.frombuffer(proc.stdout, dtype=np.float32).copy()
            detail = proc.stderr.decode("utf-8", "replace").strip()
            errors.append(f"ffmpeg: {detail or 'decode failed'}")
        except Exception as exc:
            errors.append(f"ffmpeg: {exc}")

    raise RuntimeError("could not decode audio (" + "; ".join(errors)[:300] + ")")


def transcribe_sensevoice(samples: np.ndarray) -> dict:
    model = get_sensevoice()
    with _sensevoice_infer_lock:
        res = model.generate(
            input=samples,
            cache={},
            language="auto",
            use_itn=True,
            batch_size_s=60,
        )
    if not res:
        return {"text": "", "language": "unknown"}
    raw = res[0].get("text", "") or ""
    # SenseVoice prepends tags like <|zh|><|HAPPY|><|Speech|> — read the language, strip the rest
    lang_tag = re.search(r"<\|(zh|en|yue|ja|ko)\|>", raw)
    text = re.sub(r"<\|[^|]+\|>", "", raw).strip()
    return {"text": text, "language": lang_tag.group(1) if lang_tag else "unknown"}


def transcribe_whisper(samples: np.ndarray) -> dict:
    model = get_whisper()
    language = CONFIG.get("whisper_language") or None
    with _whisper_infer_lock:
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


_AUDIO_EXT = {
    "audio/webm": ".webm", "video/webm": ".webm",
    "audio/ogg": ".ogg", "video/ogg": ".ogg",
    "audio/mp4": ".m4a", "audio/m4a": ".m4a", "audio/x-m4a": ".m4a",
    "audio/wav": ".wav", "audio/x-wav": ".wav",
    "audio/mpeg": ".mp3", "audio/mp3": ".mp3",
}


def _audio_ext(content_type: str | None, filename: str | None) -> str:
    ct = (content_type or "").split(";")[0].strip().lower()
    if ct in _AUDIO_EXT:
        return _AUDIO_EXT[ct]
    suffix = Path(filename or "").suffix.lower()
    if suffix in {".webm", ".ogg", ".m4a", ".mp4", ".wav", ".mp3"}:
        return suffix
    return ".webm"


# ---------------------------------------------------------------------------
# TTS — NeuTTS Mini-1 (local) + Edge TTS (optional online)
# The browser's built-in speechSynthesis is the final fallback on the frontend.
# ---------------------------------------------------------------------------

_neutts_model = None
_neutts_lock = threading.Lock()
_neutts_infer_lock = threading.Lock()
_neutts_error: str | None = None

_tts_cache: dict[tuple, tuple[bytes, str]] = {}
_tts_cache_lock = threading.Lock()
_TTS_CACHE_MAX = 48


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
            # telemetry=False keeps the app fully local
            _neutts_model = NeuTTSMini(telemetry=False)
            _neutts_error = None
            print("[info] NeuTTS ready")
        except Exception as exc:
            _neutts_error = f"{type(exc).__name__}: {exc}"
            raise HTTPException(status_code=503, detail=_neutts_error_detail(_neutts_error)) from exc
    return _neutts_model


def _neutts_error_detail(err: str) -> str:
    hint = ""
    lower = err.lower()
    if "huggingface" not in lower and "hugging face" not in lower and "hf_token" not in lower:
        hint = (
            "To use NeuTTS offline: accept the model license at "
            "https://huggingface.co/neuphonic/neutts-mini-1 and run `hf auth login` "
            "(or set HF_TOKEN). "
        )
    return f"NeuTTS failed: {err}. {hint}Or switch Voice output to Edge TTS / Browser in Settings."


def _split_text(text: str, limit: int = 60) -> list[str]:
    """Split long text on punctuation so each chunk stays under NeuTTS's 30 s cap."""
    text = text.strip()
    if len(text) <= limit:
        return [text] if text else []
    parts = re.findall(r"[^。！？!?，,；;：:\n]+[。！？!?，,；;：:\n]*", text) or [text]
    chunks, cur = [], ""
    for part in parts:
        if cur and len(cur) + len(part) > limit:
            chunks.append(cur)
            cur = part
        else:
            cur += part
    if cur:
        chunks.append(cur)
    out: list[str] = []
    for chunk in chunks:
        while len(chunk) > limit * 2:
            out.append(chunk[:limit])
            chunk = chunk[limit:]
        if chunk:
            out.append(chunk)
    return out


def synthesize_neutts(text: str, out_path: Path, voice: str | None) -> str:
    """Local NeuTTS Mini-1. Returns a WAV written at the natural speed.

    neutts 2.x has no speed argument; the frontend applies playbackRate instead.
    """
    import soundfile as sf
    tts = get_neutts()
    spk = voice if voice in NEUTTS_VOICES else CONFIG.get("tts_voice", "wei")
    if spk not in NEUTTS_VOICES:
        spk = "wei"
    pieces = []
    with _neutts_infer_lock:
        for chunk in _split_text(text):
            wav = tts.infer(chunk, speaker=spk, language="zh")
            pieces.append(np.asarray(wav, dtype=np.float32))
    if not pieces:
        raise HTTPException(status_code=400, detail="Nothing to synthesize")
    audio = np.concatenate(pieces) if len(pieces) > 1 else pieces[0]
    sf.write(str(out_path), audio, tts.sample_rate)
    return "audio/wav"


def synthesize_edge(text: str, out_path: Path, voice: str | None, rate: float | None) -> str:
    """Optional online Edge TTS — natural Mandarin voices, no local model."""
    if not _module_available("edge_tts"):
        raise HTTPException(
            status_code=503,
            detail="edge-tts is not installed. Run `pip install edge-tts` or switch Voice output in Settings.",
        )
    key = voice if voice in EDGE_VOICES else CONFIG.get("edge_voice", "xiaoxiao")
    voice_id = EDGE_VOICES.get(key, EDGE_VOICES["xiaoxiao"])
    r = _clamp_rate(rate if rate is not None else CONFIG.get("tts_rate", 1.0))
    rate_str = f"{int(round((r - 1.0) * 100)):+d}%"

    async def _run():
        import edge_tts
        comm = edge_tts.Communicate(text, voice_id, rate=rate_str)
        await comm.save(str(out_path))

    try:
        asyncio.run(_run())
    except Exception as exc:
        raise HTTPException(
            status_code=503,
            detail=f"Edge TTS failed (it needs an internet connection): {exc}",
        ) from exc
    if not out_path.exists() or out_path.stat().st_size == 0:
        raise HTTPException(status_code=503, detail="Edge TTS returned no audio")
    return "audio/mpeg"


def tts_audio(text: str, backend: str | None = None, voice: str | None = None,
              rate: float | None = None) -> tuple[bytes, str]:
    backend = backend or CONFIG.get("tts_backend") or "neutts"
    if backend not in ("neutts", "edge"):
        backend = "neutts"

    if backend == "neutts":
        voice = voice if voice in NEUTTS_VOICES else (
            CONFIG.get("tts_voice") if CONFIG.get("tts_voice") in NEUTTS_VOICES else "wei")
        # Natural speed is cached once; speed changes happen during playback.
        rate = 1.0
    else:
        voice = voice if voice in EDGE_VOICES else (
            CONFIG.get("edge_voice") if CONFIG.get("edge_voice") in EDGE_VOICES else "xiaoxiao")
        rate = _clamp_rate(rate)

    key = (backend, voice, rate, text)
    with _tts_cache_lock:
        hit = _tts_cache.get(key)
    if hit is not None:
        return hit

    ext = ".wav" if backend == "neutts" else ".mp3"
    out_path = Path(tempfile.gettempdir()) / f"ll_tts_{uuid.uuid4().hex}{ext}"
    try:
        if backend == "neutts":
            try:
                ctype = synthesize_neutts(text, out_path, voice)
            except HTTPException:
                raise
            except Exception as exc:
                err_text = f"{type(exc).__name__}: {exc}"
                raise HTTPException(status_code=503, detail=_neutts_error_detail(err_text)) from exc
        else:
            ctype = synthesize_edge(text, out_path, voice, rate)
        data = out_path.read_bytes()
    finally:
        try:
            out_path.unlink()
        except OSError:
            pass

    with _tts_cache_lock:
        if len(_tts_cache) >= _TTS_CACHE_MAX:
            _tts_cache.pop(next(iter(_tts_cache)))
        _tts_cache[key] = (data, ctype)
    return data, ctype


# ---------------------------------------------------------------------------
# LLM — Groq Cloud (primary) + local OpenAI-compatible (fallback)
# ---------------------------------------------------------------------------

def llm_chat_groq(messages: list[dict], model: str | None = None) -> dict:
    api_key = _groq_api_key()
    if not api_key:
        raise HTTPException(
            status_code=503,
            detail="Groq API key not set. Open Settings and add your Groq API key, or switch to Local LLM.",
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
                   "Start your local server (PolyStrata, llama.cpp, LM Studio…) or switch to Groq in Settings.",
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
    content = (content or "").strip()
    content = re.sub(r"^```(json)?\s*|\s*```$", "", content, flags=re.S).strip()
    try:
        obj = json.loads(content)
        if isinstance(obj, dict):
            words = []
            for w in (obj.get("words") or [])[:8]:
                if isinstance(w, dict) and w.get("zh"):
                    zh_w = str(w.get("zh", "")).strip()[:40]
                    words.append({
                        "zh": zh_w,
                        # pypinyin gives deterministic tone marks; the LLM value is only a fallback.
                        "pinyin": pinyin_for_word(zh_w) or str(w.get("pinyin", "")).strip()[:80],
                        "en": str(w.get("en", "")).strip()[:160],
                    })
            zh = str(obj.get("zh", "")).strip()[:2000]
            return {
                "zh":     zh,
                "pinyin": pinyin_for_sentence(zh) or str(obj.get("pinyin", "")).strip()[:2000],
                "en":     str(obj.get("en", "")).strip()[:2000],
                "note":   str(obj.get("note", "")).strip()[:1000],
                "words":  words,
            }
    except Exception:
        pass
    return {"zh": content[:2000], "pinyin": "", "en": "", "note": "", "words": []}


def _save_vocab(words: list[dict]) -> None:
    if not words:
        return
    with db() as conn:
        for w in words:
            if not w.get("zh"):
                continue
            py = pinyin_for_word(w["zh"]) or w.get("pinyin", "")
            conn.execute("""
                INSERT INTO vocabulary (zh, pinyin, en, seen_count, last_seen)
                VALUES (?, ?, ?, 1, datetime('now'))
                ON CONFLICT(zh) DO UPDATE SET
                    seen_count = seen_count + 1,
                    last_seen  = datetime('now'),
                    pinyin     = CASE WHEN excluded.pinyin != '' THEN excluded.pinyin ELSE vocabulary.pinyin END,
                    en         = CASE WHEN excluded.en != '' THEN excluded.en ELSE vocabulary.en END
            """, (w["zh"], py, w.get("en", "")))


# ---------------------------------------------------------------------------
# Request / response models
# ---------------------------------------------------------------------------

class ChatRequest(BaseModel):
    text: str
    scenario: str = "free_talk"
    mode: str = "gentle"
    history: list[dict] = Field(default_factory=list)
    session_id: str | None = None
    llm_model: str | None = None
    llm_backend: str | None = None


class TtsRequest(BaseModel):
    text: str
    backend: str | None = None
    voice: str | None = None
    rate: float | None = None


class ReviewRequest(BaseModel):
    zh: str
    rating: str   # "again" | "know"


class NewSessionRequest(BaseModel):
    scenario: str = "free_talk"


class SettingsUpdate(BaseModel):
    llm_backend: str | None = None
    llm_base_url: str | None = None
    llm_model: str | None = None
    groq_model: str | None = None
    groq_api_key: str | None = None   # omitted = keep, "" = clear, other = replace
    asr_backend: str | None = None
    whisper_model: str | None = None
    whisper_language: str | None = None   # "" or null clears it
    tts_backend: str | None = None
    tts_voice: str | None = None
    edge_voice: str | None = None
    tts_rate: float | None = None
    history_turns: int | None = None


def apply_settings(patch: dict) -> dict:
    """Validate and persist a settings patch. Unknown keys are ignored."""
    global _whisper_model, _whisper_error
    clean: dict = {}
    old_cfg = dict(CONFIG)

    if "llm_backend" in patch:
        v = patch["llm_backend"]
        if v not in ("groq", "local"):
            raise HTTPException(status_code=400, detail="llm_backend must be 'groq' or 'local'")
        clean["llm_backend"] = v

    if "llm_base_url" in patch:
        v = str(patch["llm_base_url"] or "").strip().rstrip("/")
        if not re.match(r"^https?://", v) or len(v) > 300:
            raise HTTPException(status_code=400, detail="llm_base_url must start with http:// or https://")
        clean["llm_base_url"] = v

    for key, label in (("llm_model", "Local model name"), ("groq_model", "Groq model")):
        if key in patch:
            v = str(patch[key] or "").strip()
            if not v or len(v) > 120:
                raise HTTPException(status_code=400, detail=f"{label} must be 1–120 characters")
            clean[key] = v

    if "groq_api_key" in patch:
        raw = str(patch["groq_api_key"] or "").strip()
        if raw == "":
            clean["groq_api_key"] = ""          # explicitly cleared
        else:
            if len(raw) > 300:
                raise HTTPException(status_code=400, detail="Groq API key is too long")
            clean["groq_api_key"] = raw

    if "asr_backend" in patch:
        if patch["asr_backend"] not in ("sensevoice", "whisper"):
            raise HTTPException(status_code=400, detail="asr_backend must be 'sensevoice' or 'whisper'")
        clean["asr_backend"] = patch["asr_backend"]

    if "whisper_model" in patch:
        if patch["whisper_model"] not in WHISPER_MODELS:
            raise HTTPException(status_code=400, detail=f"whisper_model must be one of {WHISPER_MODELS}")
        clean["whisper_model"] = patch["whisper_model"]

    if "whisper_language" in patch:
        v = patch["whisper_language"]
        if v in (None, ""):
            clean["whisper_language"] = None
        else:
            v = str(v).strip().lower()
            if not re.match(r"^[a-z]{2,3}(-[a-z0-9]{2,8})?$", v):
                raise HTTPException(status_code=400, detail="whisper_language must be a language code like 'zh' or 'en'")
            clean["whisper_language"] = v

    if "tts_backend" in patch:
        if patch["tts_backend"] not in ("neutts", "edge", "browser"):
            raise HTTPException(status_code=400, detail="tts_backend must be 'neutts', 'edge' or 'browser'")
        clean["tts_backend"] = patch["tts_backend"]

    if "tts_voice" in patch:
        if patch["tts_voice"] not in NEUTTS_VOICES:
            raise HTTPException(status_code=400, detail=f"tts_voice must be one of {list(NEUTTS_VOICES)}")
        clean["tts_voice"] = patch["tts_voice"]

    if "edge_voice" in patch:
        if patch["edge_voice"] not in EDGE_VOICES:
            raise HTTPException(status_code=400, detail=f"edge_voice must be one of {list(EDGE_VOICES)}")
        clean["edge_voice"] = patch["edge_voice"]

    if "tts_rate" in patch:
        clean["tts_rate"] = _clamp_rate(patch["tts_rate"])

    if "history_turns" in patch:
        try:
            turns = int(patch["history_turns"])
        except (TypeError, ValueError):
            raise HTTPException(status_code=400, detail="history_turns must be a number") from None
        if not 1 <= turns <= 30:
            raise HTTPException(status_code=400, detail="history_turns must be between 1 and 30")
        clean["history_turns"] = turns

    with _config_lock:
        new_cfg = dict(CONFIG)
        new_cfg.update(clean)
        save_config_file(new_cfg)
        CONFIG.clear()
        CONFIG.update(new_cfg)
        if clean.get("whisper_model") and clean["whisper_model"] != old_cfg.get("whisper_model"):
            # Drop the cached Whisper model so the next request loads the new size.
            _whisper_model = None
            _whisper_error = None
    return public_settings()


# ---------------------------------------------------------------------------
# Settings API
# ---------------------------------------------------------------------------

@app.get("/api/settings")
def get_settings():
    return public_settings()


@app.put("/api/settings")
def put_settings(req: SettingsUpdate):
    patch = req.model_dump(exclude_unset=True)
    return apply_settings(patch)


# ---------------------------------------------------------------------------
# API endpoints
# ---------------------------------------------------------------------------

_llm_probe_cache: dict = {}


def _probe_local_llm(base_url: str) -> tuple[bool, list]:
    """GET {base_url}/models with a short timeout, cached briefly to keep /api/health fast.

    Only called when the local backend is selected: on Windows a refused localhost
    connection can take ~2 s, which would otherwise slow every status poll for Groq users.
    """
    now = time.monotonic()
    cached = _llm_probe_cache
    if cached.get("base_url") == base_url and now - cached.get("at", 0.0) < 2.0:
        return cached.get("reachable", False), cached.get("models", [])
    reachable, models = False, []
    try:
        resp = requests.get(base_url + "/models", timeout=1.5)
        if resp.status_code == 200:
            reachable = True
            models = [m.get("id") for m in resp.json().get("data", []) if isinstance(m, dict)]
    except Exception:
        pass
    _llm_probe_cache.update({"base_url": base_url, "at": now, "reachable": reachable, "models": models})
    return reachable, models


@app.get("/api/health")
def health():
    result = {
        "asr_backend": CONFIG["asr_backend"],
        "whisper_model": CONFIG["whisper_model"],
        "ffmpeg_found": bool(find_ffmpeg()),
        "whisper_installed": _module_available("faster_whisper"),
        "whisper_loaded": _whisper_model is not None,
        "whisper_error": _whisper_error,
        "sensevoice_installed": _module_available("funasr"),
        "sensevoice_loaded": _sensevoice_model is not None,
        "sensevoice_error": _sensevoice_error,
        "tts_backend": CONFIG["tts_backend"],
        "neutts_installed": _module_available("neutts"),
        "neutts_loaded": _neutts_model is not None,
        "neutts_error": _neutts_error,
        "edge_tts_installed": _module_available("edge_tts"),
        "llm_backend": CONFIG["llm_backend"],
        "llm_base_url": CONFIG["llm_base_url"],
        "llm_model": CONFIG["llm_model"],
        "groq_model": CONFIG["groq_model"],
        "groq_key_set": bool(_groq_api_key()),
        "groq_key_from_env": bool(os.environ.get("GROQ_API_KEY", "")),
        "llm_reachable": False,
        "llm_models": [],
    }

    # Check local LLM reachability only when it is the selected backend.
    if CONFIG["llm_backend"] == "local":
        reachable, models = _probe_local_llm(CONFIG["llm_base_url"].rstrip("/"))
        result["llm_reachable"] = reachable
        result["llm_models"] = models

    return result


@app.post("/api/transcribe")
def transcribe(audio: UploadFile = File(...)):
    # NOTE: plain `def` on purpose — FastAPI runs it in a worker thread, so slow model
    # loading / CPU inference never blocks the event loop (health checks, UI, TTS, chat).
    data = audio.file.read()
    if not data:
        raise HTTPException(status_code=400, detail="Empty audio payload")
    if len(data) > MAX_AUDIO_BYTES:
        raise HTTPException(status_code=413, detail="Recording is too large (max 25 MB)")
    if not _module_available("funasr") and not _module_available("faster_whisper"):
        raise HTTPException(
            status_code=503,
            detail="Speech recognition is not installed (lite mode). "
                   "Start with the full launcher (`start.bat`) to enable voice input, or type instead.",
        )

    ext = _audio_ext(audio.content_type, audio.filename)
    tmp_path = Path(tempfile.gettempdir()) / f"ll_audio_{uuid.uuid4().hex}{ext}"
    tmp_path.write_bytes(data)
    try:
        samples = _decode_audio(str(tmp_path))
    except Exception as exc:
        print(f"[warn] could not decode recording: {exc}")
        raise HTTPException(
            status_code=400,
            detail="Could not decode the recording — please try again.",
        ) from exc
    finally:
        try:
            tmp_path.unlink()
        except OSError:
            pass

    if samples.size < 1600:  # under 0.1 s at 16 kHz
        raise HTTPException(status_code=400, detail="Recording was too short — hold the mic a little longer.")
    if float(np.abs(samples).max()) < 1e-4:
        raise HTTPException(status_code=400, detail="Recording was silent — check your microphone input.")

    backend = CONFIG.get("asr_backend", "sensevoice")
    attempts = ["sensevoice", "whisper"] if backend == "sensevoice" else ["whisper"]
    errors: list[str] = []
    result = None
    for name in attempts:
        needed = "funasr" if name == "sensevoice" else "faster_whisper"
        if not _module_available(needed):
            errors.append(f"{name}: not installed")
            continue
        try:
            if name == "sensevoice":
                result = transcribe_sensevoice(samples)
            else:
                result = transcribe_whisper(samples)
            result["engine"] = name
            break
        except Exception as exc:
            errors.append(f"{name}: {exc}")
            print(f"[warn] {name} failed ({exc})")

    if result is None:
        raise HTTPException(status_code=500, detail="Transcription failed — " + " | ".join(errors)[:400])
    return result


@app.post("/api/chat")
def chat(req: ChatRequest):
    text = (req.text or "").strip()
    if not text:
        raise HTTPException(status_code=400, detail="Empty message")

    scenario_key = req.scenario if req.scenario in SCENARIOS else "free_talk"
    mode = req.mode if req.mode in MODE_INSTRUCTIONS else "gentle"

    system = SYSTEM_PROMPT_TEMPLATE.format(
        scenario=SCENARIOS[scenario_key],
        mode_instruction=MODE_INSTRUCTIONS[mode],
    )

    # Gently recycle words that are due for review, like a spaced-repetition tutor would.
    try:
        with db() as conn:
            due_rows = conn.execute(
                """SELECT zh FROM vocabulary
                   WHERE due_at IS NULL OR due_at <= datetime('now')
                   ORDER BY CASE WHEN due_at IS NULL THEN 0 ELSE 1 END,
                            seen_count DESC, last_seen DESC
                   LIMIT 5"""
            ).fetchall()
        if due_rows:
            system += (
                "\nThe learner is reviewing these words: "
                + ", ".join(r["zh"] for r in due_rows)
                + ". If one or two of them fit naturally, reuse them in your reply; never force them."
            )
    except Exception:
        pass

    turns = int(CONFIG.get("history_turns", 8))
    history = [
        {"role": h["role"], "content": h["content"]}
        for h in req.history
        if isinstance(h, dict)
        and h.get("role") in ("user", "assistant")
        and isinstance(h.get("content"), str)
        and 0 < len(h["content"]) <= 2000
    ]
    history = history[-(turns * 2):]

    messages = [{"role": "system", "content": system}]
    messages.extend(history)
    messages.append({"role": "user", "content": text[:2000]})

    result = llm_chat(messages, model=req.llm_model, backend=req.llm_backend)
    parsed = parse_llm_reply(result["content"])
    parsed["model"] = result["model"]

    # Persist to DB if session_id provided
    session_id = (req.session_id or "").strip()[:64]
    if session_id:
        try:
            with db() as conn:
                conn.execute(
                    "INSERT OR IGNORE INTO sessions (id, scenario) VALUES (?, ?)",
                    (session_id, scenario_key),
                )
                conn.execute(
                    "INSERT INTO messages (session_id, role, content) VALUES (?, 'user', ?)",
                    (session_id, text[:2000]),
                )
                conn.execute(
                    """INSERT INTO messages
                       (session_id, role, content, zh, pinyin, en, note, words)
                       VALUES (?, 'assistant', ?, ?, ?, ?, ?, ?)""",
                    (session_id, parsed["zh"], parsed["zh"],
                     parsed["pinyin"], parsed["en"], parsed["note"],
                     json.dumps(parsed["words"], ensure_ascii=False)),
                )
        except Exception as exc:
            print(f"[warn] could not save to history DB: {exc}")

    # Persist vocab words
    try:
        _save_vocab(parsed.get("words", []))
    except Exception as exc:
        print(f"[warn] could not save vocabulary: {exc}")

    return parsed


@app.post("/api/tts")
def tts(req: TtsRequest):
    text = req.text.strip()[:MAX_TTS_CHARS]
    if not text:
        raise HTTPException(status_code=400, detail="Empty text for TTS")
    try:
        data, ctype = tts_audio(text, backend=req.backend, voice=req.voice, rate=req.rate)
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"TTS failed: {exc}") from exc
    return Response(content=data, media_type=ctype, headers={"Cache-Control": "no-store"})


# ---------------------------------------------------------------------------
# History API
# ---------------------------------------------------------------------------

@app.post("/api/sessions")
def create_session(req: NewSessionRequest):
    session_id = str(uuid.uuid4())
    scenario = req.scenario if req.scenario in SCENARIOS else "free_talk"
    with db() as conn:
        conn.execute(
            "INSERT INTO sessions (id, scenario) VALUES (?, ?)",
            (session_id, scenario),
        )
    return {"session_id": session_id, "scenario": scenario}


@app.get("/api/sessions")
def list_sessions():
    with db() as conn:
        rows = conn.execute(
            """
            SELECT s.id, s.scenario, s.created_at,
                   (SELECT COUNT(*) FROM messages m WHERE m.session_id = s.id) AS message_count,
                   (SELECT content FROM messages m WHERE m.session_id = s.id ORDER BY m.id DESC LIMIT 1) AS last_message,
                   (SELECT created_at FROM messages m WHERE m.session_id = s.id ORDER BY m.id DESC LIMIT 1) AS last_at
            FROM sessions s
            WHERE EXISTS (SELECT 1 FROM messages m WHERE m.session_id = s.id)
            ORDER BY COALESCE(last_at, s.created_at) DESC
            LIMIT 50
            """
        ).fetchall()
    return [dict(r) for r in rows]


def _message_row(row: sqlite3.Row) -> dict:
    d = dict(row)
    if d.get("words"):
        try:
            d["words"] = json.loads(d["words"])
        except Exception:
            d["words"] = []
    else:
        d["words"] = []
    if isinstance(d.get("words"), list):
        for w in d["words"]:
            if isinstance(w, dict) and w.get("zh"):
                w["pinyin"] = pinyin_for_word(w["zh"]) or w.get("pinyin", "")
    # Old saved replies may carry the LLM's pinyin — recompute it deterministically.
    if d.get("zh"):
        fixed = pinyin_for_sentence(d["zh"])
        if fixed:
            d["pinyin"] = fixed
    return d


@app.get("/api/sessions/{session_id}")
def get_session(session_id: str):
    with db() as conn:
        session = conn.execute(
            "SELECT id, scenario, created_at FROM sessions WHERE id = ?", (session_id,)
        ).fetchone()
        if session is None:
            raise HTTPException(status_code=404, detail="Session not found")
        rows = conn.execute(
            """SELECT role, content, zh, pinyin, en, note, words, created_at
               FROM messages WHERE session_id = ? ORDER BY id""",
            (session_id,),
        ).fetchall()
    out = dict(session)
    out["messages"] = [_message_row(r) for r in rows]
    return out


@app.delete("/api/sessions/{session_id}")
def delete_session(session_id: str):
    with db() as conn:
        conn.execute("DELETE FROM messages WHERE session_id = ?", (session_id,))
        cur = conn.execute("DELETE FROM sessions WHERE id = ?", (session_id,))
    return {"deleted": cur.rowcount > 0}


_VOCAB_COLUMNS = (
    "zh", "pinyin", "en", "seen_count", "last_seen",
    "reps", "lapses", "interval_days", "due_at",
)


def _vocab_card(row: sqlite3.Row) -> dict:
    d = dict(row)
    py = pinyin_for_word(d.get("zh", ""))
    if py:
        d["pinyin"] = py
    return d


@app.get("/api/vocabulary")
def get_vocabulary(limit: int = 200):
    limit = max(1, min(limit, 1000))
    with db() as conn:
        rows = conn.execute(
            f"""SELECT {', '.join(_VOCAB_COLUMNS)}
                FROM vocabulary ORDER BY seen_count DESC, last_seen DESC LIMIT ?""",
            (limit,),
        ).fetchall()
    return [_vocab_card(r) for r in rows]


@app.get("/api/vocabulary/export")
def export_vocabulary(format: str = "csv"):
    """Download the word bank as a CSV spreadsheet or an Anki-importable TSV."""
    fmt = (format or "csv").strip().lower()
    if fmt not in ("csv", "anki", "tsv"):
        raise HTTPException(status_code=400, detail="format must be 'csv' or 'anki'")
    with db() as conn:
        rows = conn.execute(
            f"""SELECT {', '.join(_VOCAB_COLUMNS)}
                FROM vocabulary ORDER BY zh"""
        ).fetchall()
    cards = [_vocab_card(r) for r in rows]

    if fmt in ("anki", "tsv"):
        def clean(value) -> str:
            return re.sub(r"[\t\r\n]+", " ", str(value or "")).strip()
        # Anki's Chinese note type: Hanzi <tab> Pinyin <tab> English
        lines = ["\t".join((clean(c["zh"]), clean(c["pinyin"]), clean(c["en"]))) for c in cards]
        body = ("\n".join(lines) + "\n") if lines else ""
        return Response(
            content=body.encode("utf-8"),
            media_type="text/tab-separated-values; charset=utf-8",
            headers={"Content-Disposition": 'attachment; filename="mandarin-vocabulary-anki.tsv"'},
        )

    buf = io.StringIO()
    writer = csv.writer(buf, lineterminator="\n")
    writer.writerow(_VOCAB_COLUMNS)
    for c in cards:
        writer.writerow(["" if c.get(k) is None else c.get(k) for k in _VOCAB_COLUMNS])
    # UTF-8 BOM so Excel opens the Chinese text correctly.
    body = ("\ufeff" + buf.getvalue()).encode("utf-8")
    return Response(
        content=body,
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": 'attachment; filename="mandarin-vocabulary.csv"'},
    )


# ---------------------------------------------------------------------------
# Vocabulary review — simple spaced repetition (Again / Know)
# ---------------------------------------------------------------------------

# Days until the next review after successive "Know" answers (then capped).
REVIEW_INTERVALS = (1, 3, 7, 14, 30, 60, 120, 180)


def _review_counts(conn) -> tuple[int, int, str | None]:
    due = conn.execute(
        "SELECT COUNT(*) FROM vocabulary WHERE due_at IS NULL OR due_at <= datetime('now')"
    ).fetchone()[0]
    total = conn.execute("SELECT COUNT(*) FROM vocabulary").fetchone()[0]
    next_due = conn.execute(
        "SELECT MIN(due_at) FROM vocabulary WHERE due_at IS NOT NULL AND due_at > datetime('now')"
    ).fetchone()[0]
    return int(due), int(total), next_due


@app.get("/api/review")
def get_review_queue(limit: int = 30):
    limit = max(1, min(limit, 100))
    with db() as conn:
        due, total, next_due = _review_counts(conn)
        rows = conn.execute(
            f"""SELECT {', '.join(_VOCAB_COLUMNS)}
                FROM vocabulary
                WHERE due_at IS NULL OR due_at <= datetime('now')
                ORDER BY CASE WHEN due_at IS NULL THEN 0 ELSE 1 END,
                         due_at ASC, seen_count DESC, last_seen DESC
                LIMIT ?""",
            (limit,),
        ).fetchall()
    return {
        "cards": [_vocab_card(r) for r in rows],
        "due": due,
        "total": total,
        "next_due": next_due,
    }


@app.post("/api/review")
def review_word(req: ReviewRequest):
    zh = (req.zh or "").strip()[:40]
    rating = (req.rating or "").strip().lower()
    if not zh:
        raise HTTPException(status_code=400, detail="Missing word")
    if rating not in ("again", "know"):
        raise HTTPException(status_code=400, detail="rating must be 'again' or 'know'")
    with db() as conn:
        row = conn.execute(
            "SELECT zh, reps FROM vocabulary WHERE zh = ?", (zh,)
        ).fetchone()
        if row is None:
            raise HTTPException(status_code=404, detail="Word not found in your vocabulary bank")
        reps = int(row["reps"] or 0)
        if rating == "know":
            interval = float(REVIEW_INTERVALS[min(reps, len(REVIEW_INTERVALS) - 1)])
            reps += 1
            conn.execute(
                "UPDATE vocabulary SET reps = ?, interval_days = ?, due_at = datetime('now', ?) "
                "WHERE zh = ?",
                (reps, interval, f"+{int(interval)} days", zh),
            )
        else:
            # Shown again later this session; also comes due again in 10 minutes.
            conn.execute(
                "UPDATE vocabulary SET reps = 0, lapses = lapses + 1, interval_days = 0, "
                "due_at = datetime('now', '+10 minutes') WHERE zh = ?",
                (zh,),
            )
        updated = conn.execute(
            f"SELECT {', '.join(_VOCAB_COLUMNS)} FROM vocabulary WHERE zh = ?", (zh,)
        ).fetchone()
        due, total, next_due = _review_counts(conn)
    card = _vocab_card(updated)
    card.update({"rating": rating, "due": due, "total": total, "next_due": next_due})
    return card


# ---------------------------------------------------------------------------
# Static UI
# ---------------------------------------------------------------------------

app.mount("/", StaticFiles(directory=str(BASE_DIR / "static"), html=True), name="static")


# ---------------------------------------------------------------------------
# Launcher helpers
# ---------------------------------------------------------------------------

def _port_in_use(port: int, host: str = "127.0.0.1") -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.settimeout(0.3)
        return sock.connect_ex((host, port)) == 0


def _is_our_server(host: str, port: int) -> bool:
    try:
        resp = requests.get(f"http://{host}:{port}/api/health", timeout=1.5)
        return resp.status_code == 200 and "tts_backend" in resp.json()
    except Exception:
        return False


if __name__ == "__main__":
    import uvicorn

    host = str(CONFIG["host"])
    port = int(CONFIG["port"])
    url = f"http://{host}:{port}"
    probe_host = "127.0.0.1" if host in ("0.0.0.0", "::") else host
    open_browser = "--no-browser" not in sys.argv and not os.environ.get("LL_NO_BROWSER")

    if _port_in_use(port, probe_host):
        if _is_our_server(probe_host, port):
            print(f"Language Learner is already running at {url} - opening it in your browser.")
            if open_browser:
                webbrowser.open(url)
            sys.exit(0)
        for candidate in range(port + 1, port + 21):
            if not _port_in_use(candidate, probe_host):
                print(f"[warn] port {port} is in use by another app - using {candidate} instead")
                port = candidate
                url = f"http://{host}:{port}"
                break
        else:
            print(f"[error] ports {port}–{port + 20} are all in use. Close another app or change 'port' in config.json.")
            sys.exit(1)

    print("=" * 60)
    print("Language Learner v2")
    print(f"  open  {url}")
    print(f"  LLM   {CONFIG['llm_backend']} / "
          f"{CONFIG['groq_model'] if CONFIG['llm_backend'] == 'groq' else CONFIG['llm_model']}")
    print(f"  ASR   {CONFIG['asr_backend']}")
    print(f"  TTS   {CONFIG['tts_backend']} / voice={CONFIG['tts_voice']} rate={CONFIG['tts_rate']}")
    print("  Models load lazily on first use — the first request can be slow.")
    print("=" * 60)

    if open_browser:
        threading.Timer(1.2, lambda: webbrowser.open(url)).start()
    uvicorn.run(app, host=host, port=port)
