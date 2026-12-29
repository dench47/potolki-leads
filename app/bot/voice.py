from __future__ import annotations

import asyncio
import logging
from pathlib import Path

from app.config import Settings

logger = logging.getLogger(__name__)


class Transcriber:
    async def transcribe(self, audio_path: Path) -> str:  # pragma: no cover
        raise NotImplementedError


class FasterWhisperTranscriber(Transcriber):
    """Local Russian speech-to-text with faster-whisper (no external paid APIs).

    The model is loaded lazily on the first voice message and kept in memory:
    loading small/int8 takes about 15 seconds on a 1 CPU VPS, while cached
    transcription of a short voice message takes about 11-13 seconds. Add swap
    on a 2 GB server (see docs/DEPLOY.md).
    """

    def __init__(self, settings: Settings):
        self.model_name = settings.whisper_model
        self.device = settings.whisper_device
        self.compute_type = settings.whisper_compute_type
        self.models_dir = Path(settings.whisper_models_dir)
        self._model = None
        self._load_lock = asyncio.Lock()

    def _load_model(self):
        from faster_whisper import WhisperModel  # lazy: heavy dependency, not needed for texts

        self.models_dir.mkdir(parents=True, exist_ok=True)
        return WhisperModel(
            self.model_name,
            device=self.device,
            compute_type=self.compute_type,
            download_root=str(self.models_dir),
        )

    def _transcribe_sync(self, audio_path: Path) -> str:
        segments, _info = self._model.transcribe(
            str(audio_path),
            language="ru",
            vad_filter=True,
            beam_size=1,
        )
        parts = [segment.text.strip() for segment in segments if segment.text and segment.text.strip()]
        return " ".join(" ".join(parts).split())

    async def transcribe(self, audio_path: Path) -> str:
        if self._model is None:
            async with self._load_lock:
                if self._model is None:
                    self._model = await asyncio.to_thread(self._load_model)
        return await asyncio.to_thread(self._transcribe_sync, Path(audio_path))
