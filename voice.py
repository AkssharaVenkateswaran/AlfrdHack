"""ElevenLabs speech-to-text and text-to-speech for Callback.

Reads ELEVENLABS_API_KEY from the environment (or .env) or Streamlit secrets.
Never hardcodes API keys and never crashes on network or API errors.
"""

from __future__ import annotations

import os
from decimal import Decimal
from pathlib import Path
from typing import BinaryIO

import requests
from dotenv import load_dotenv

load_dotenv()

ELEVENLABS_BASE_URL = "https://api.elevenlabs.io/v1"
# Premade clear, friendly British voice ("Alice") — works on Free and paid ElevenLabs plans.
DEFAULT_VOICE_ID = "Xb7hH8MSUJpSbSDYk0k2"
DEFAULT_TTS_MODEL = "eleven_multilingual_v2"
DEFAULT_STT_MODEL = "scribe_v2"
DEFAULT_OUTPUT_FORMAT = "mp3_44100_128"

_TTS_CACHE: dict[tuple[str, str], bytes] = {}
_LAST_ERROR: str | None = None


def _find_secret_key(mapping, target: str = "elevenlabs_api_key") -> str:
    """Recursively look up ``target`` (case-insensitive) in a dict-like st.secrets object."""
    try:
        items = mapping.items()
    except Exception:  # noqa: BLE001
        return ""
    for k, v in items:
        if str(k).strip().lower() == target and isinstance(v, str) and v.strip():
            return v.strip()
        if hasattr(v, "items"):
            found = _find_secret_key(v, target)
            if found:
                return found
    return ""


def get_api_key() -> str:
    """Return ELEVENLABS_API_KEY from the environment or st.secrets, or '' if unset."""
    for name in ("ELEVENLABS_API_KEY", "elevenlabs_api_key"):
        key = os.environ.get(name, "").strip()
        if key:
            return key
    try:
        import streamlit as st

        direct = st.secrets.get("ELEVENLABS_API_KEY", "")
        if isinstance(direct, str) and direct.strip():
            return direct.strip()
        found = _find_secret_key(st.secrets)
        if found:
            return found
    except Exception:  # noqa: BLE001
        pass
    return ""


def is_configured() -> bool:
    """True when an ElevenLabs API key is available."""
    return bool(get_api_key())


def get_voice_id(voice_id: str | None = None) -> str:
    """Return the configured British voice ID (defaulting to Eldrin)."""
    if voice_id:
        return voice_id.strip()
    return os.environ.get("ELEVENLABS_VOICE_ID", "").strip() or DEFAULT_VOICE_ID


def get_last_error() -> str | None:
    """Return the most recent friendly error message, if any."""
    return _LAST_ERROR


def clear_cache() -> None:
    """Clear the in-memory TTS audio cache (useful in tests)."""
    _TTS_CACHE.clear()


def _report_error(message: str, *, show_ui: bool = True) -> None:
    global _LAST_ERROR
    _LAST_ERROR = message
    if not show_ui:
        return
    try:
        import streamlit as st
        from streamlit.runtime.scriptrunner import get_script_run_ctx

        if get_script_run_ctx() is not None:
            st.warning(message)
    except Exception:  # noqa: BLE001
        pass


def _read_audio_input(
    audio: bytes | bytearray | Path | str | BinaryIO,
    filename: str | None = None,
) -> tuple[bytes | None, str, str | None]:
    """Normalise bytes, path, or file-like input into (audio_bytes, filename, error)."""
    if isinstance(audio, (bytes, bytearray)):
        return bytes(audio), filename or "voice_note.wav", None
    if isinstance(audio, (str, Path)):
        path = Path(audio)
        try:
            if not path.is_file():
                return None, filename or path.name, "We couldn't find that audio file. Please try uploading it again."
            return path.read_bytes(), filename or path.name, None
        except OSError:
            return None, filename or path.name, "We couldn't read that audio file. Please try another file."
    if hasattr(audio, "read"):
        try:
            data = audio.read()
            name = filename or getattr(audio, "name", None) or "voice_note.wav"
            return bytes(data), str(name), None
        except Exception:  # noqa: BLE001
            return None, filename or "voice_note.wav", "We couldn't read that audio input."
    return None, filename or "voice_note.wav", "Unsupported audio input."


def transcribe(
    audio: bytes | bytearray | Path | str | BinaryIO,
    *,
    filename: str | None = None,
    show_error: bool = True,
) -> str:
    """Transcribe audio bytes or an audio file path via ElevenLabs Speech-to-Text.

    Returns the transcript string, or '' on failure (reporting a friendly error and never crashing).
    """
    global _LAST_ERROR
    _LAST_ERROR = None

    raw_bytes, fname, read_err = _read_audio_input(audio, filename)
    if read_err:
        _report_error(read_err, show_ui=show_error)
        return ""
    if not raw_bytes:
        _report_error("That audio recording is empty. Please record or upload a voice note first.", show_ui=show_error)
        return ""

    api_key = get_api_key()
    if not api_key:
        _report_error(
            "Voice transcription isn't set up right now (ELEVENLABS_API_KEY is not configured).",
            show_ui=show_error,
        )
        return ""

    try:
        response = requests.post(
            f"{ELEVENLABS_BASE_URL}/speech-to-text",
            headers={"xi-api-key": api_key},
            data={"model_id": DEFAULT_STT_MODEL},
            files={"file": (fname, raw_bytes)},
            timeout=60,
        )
        if response.status_code != 200:
            _report_error(
                "Sorry, we couldn't transcribe that voice note right now. Please try again or type it in below.",
                show_ui=show_error,
            )
            return ""
        payload = response.json()
        text = str(payload.get("text") or "").strip()
        if not text:
            _report_error(
                "We couldn't hear any words in that recording. Please try again or type the reply below.",
                show_ui=show_error,
            )
            return ""
        return text
    except Exception:  # noqa: BLE001
        _report_error(
            "Sorry, we couldn't reach the transcription service right now. Please try again or type it in below.",
            show_ui=show_error,
        )
        return ""


def speak(text: str, *, voice_id: str | None = None) -> bytes | None:
    """Convert ``text`` to MP3 bytes via ElevenLabs Text-to-Speech (British voice).

    Caches results by (text, voice_id) so identical sentences are not paid for twice.
    Returns None on failure and never crashes.
    """
    clean = (text or "").strip()
    if not clean:
        return None

    vid = get_voice_id(voice_id)
    cache_key = (clean, vid)
    if cache_key in _TTS_CACHE:
        return _TTS_CACHE[cache_key]

    api_key = get_api_key()
    if not api_key:
        return None

    try:
        response = requests.post(
            f"{ELEVENLABS_BASE_URL}/text-to-speech/{vid}",
            params={"output_format": DEFAULT_OUTPUT_FORMAT},
            headers={
                "xi-api-key": api_key,
                "Accept": "audio/mpeg",
                "Content-Type": "application/json",
            },
            json={
                "text": clean,
                "model_id": DEFAULT_TTS_MODEL,
            },
            timeout=30,
        )
        if response.status_code != 200 or not response.content:
            return None
        audio_bytes = bytes(response.content)
        _TTS_CACHE[cache_key] = audio_bytes
        return audio_bytes
    except Exception:  # noqa: BLE001
        return None


def fiona_speech_text(item: dict) -> str:
    """Build a short spoken briefing for Fiona: why the item is held/conflicting and the one question."""
    item_id = str(item.get("id") or item.get("item_id") or "")
    status = str(item.get("status") or "held")
    reason = str(item.get("reason") or "").strip().rstrip(".")
    payee = str(item.get("payee") or "").strip()
    raw_amount = item.get("amount")

    parts: list[str] = []
    if item_id.startswith("flag-"):
        prefix = "Held flag" if status == "held" else "Conflicting flag"
        if payee:
            parts.append(f"{prefix} from {payee}.")
        else:
            parts.append(f"{prefix}.")
    else:
        amount_str = ""
        if raw_amount is not None:
            try:
                amount_str = f" for £{abs(Decimal(str(raw_amount))):,.2f}"
            except Exception:  # noqa: BLE001
                amount_str = ""
        label = "Held item" if status == "held" else "Conflicting item"
        if payee:
            parts.append(f"{label}: {payee}{amount_str}.")
        else:
            parts.append(f"{label}{amount_str}.")

    if reason:
        why = "Why it's held" if status == "held" else "Why it's conflicting"
        parts.append(f"{why}: {reason}.")

    if status == "conflicting":
        parts.append("Question for Fiona: which record is right — should we clear, reopen, or hold this item?")
    else:
        parts.append("Question for Fiona: should we clear this item, reopen it, or keep it held?")

    return " ".join(parts)
