"""Text to speech and speech to text. Keys come from environment variables only."""

from __future__ import annotations

import os
from pathlib import Path

DATA_DIR = Path(__file__).resolve().parent / "data"


def speak(text: str) -> str | None:
    """Render ``text`` to an audio file and return its path, or None if unavailable.

    Stub: returns None until ElevenLabs TTS is wired in (needs ELEVENLABS_API_KEY).
    """
    if not os.environ.get("ELEVENLABS_API_KEY") or not text.strip():
        return None
    return None


def transcribe(audio_path: str) -> str:
    """Return the transcript for ``audio_path``.

    Uses the pack's ``this-week/<client>/transcripts/<stem>.txt`` when it exists.
    Otherwise returns "" until a speech-to-text service is wired in.
    """
    stem = Path(audio_path).stem
    for transcript in DATA_DIR.glob(f"this-week/*/transcripts/{stem}.txt"):
        return transcript.read_text(encoding="utf-8").strip()
    return ""
