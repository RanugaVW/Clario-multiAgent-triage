"""Local speech-to-text transcription using faster-whisper."""

from __future__ import annotations

import os
from functools import lru_cache
from io import BytesIO

from faster_whisper import WhisperModel

__MODEL_SIZE = os.environ.get("WHISPER_MODEL_SIZE", "base.en")
__DEVICE = os.environ.get("WHISPER_DEVICE", "cpu")
__COMPUTE_TYPE = os.environ.get("WHISPER_COMPUTE_TYPE", "int8")

@lru_cache(maxsize=1)
def __model() -> WhisperModel:
    """Load the whisper model once per process."""
    return WhisperModel(__MODEL_SIZE, device=__DEVICE, compute_type=__COMPUTE_TYPE)

def transcribe_audio(audio_bytes: bytes) -> str:
    """Transcribe audio bytes to text using faster-whisper."""
    segments, __info = __model().transcribe(BytesIO(audio_bytes), beam_size=5)
    return " ".join(segment.text for segment in segments).strip()