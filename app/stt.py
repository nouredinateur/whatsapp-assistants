"""Speech to text for WhatsApp voice notes (OGG/Opus), with local faster-whisper."""

import io
import os
from functools import lru_cache


@lru_cache(maxsize=1)
def _model():
    from faster_whisper import WhisperModel  # optional extra: uv sync --extra voice

    return WhisperModel(os.environ.get("WHISPER_MODEL", "small"), device="cpu", compute_type="int8")


def transcribe(audio: bytes) -> str:
    # vad_filter: no text is invented on silence or noise.
    segments, _ = _model().transcribe(io.BytesIO(audio), language="fr", vad_filter=True)
    return " ".join(s.text.strip() for s in segments).strip()
