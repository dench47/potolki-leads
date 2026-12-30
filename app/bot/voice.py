from __future__ import annotations

import asyncio
import json
import logging
from dataclasses import dataclass
from pathlib import Path

from app.config import Settings

logger = logging.getLogger(__name__)


@dataclass
class VoiceResult:
    text: str
    alt_text: str | None = None


class Transcriber:
    async def transcribe(self, audio_path: Path) -> str:  # pragma: no cover
        raise NotImplementedError

    async def transcribe_detailed(self, audio_path: Path) -> VoiceResult:
        text = await self.transcribe(audio_path)
        return VoiceResult(text=text, alt_text=None)


class FasterWhisperTranscriber(Transcriber):
    """Local Russian speech-to-text with faster-whisper (no external paid APIs)."""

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


class VoskTranscriber:
    """Second local Russian ASR: better at names and dictated digits, much faster."""

    def __init__(self, settings: Settings):
        self.model_dir = Path(settings.vosk_model_dir)
        self._model = None
        self._load_lock = asyncio.Lock()

    def _load_model(self):
        from vosk import Model, SetLogLevel

        SetLogLevel(-1)
        return Model(str(self.model_dir))

    def _transcribe_sync(self, audio_path: Path) -> str:
        import numpy as np
        from faster_whisper.audio import decode_audio
        from vosk import KaldiRecognizer

        audio = decode_audio(str(audio_path), sampling_rate=16000)
        pcm = (np.clip(audio, -1.0, 1.0) * 32767).astype(np.int16).tobytes()
        recognizer = KaldiRecognizer(self._model, 16000)
        recognizer.AcceptWaveform(pcm)
        result = json.loads(recognizer.FinalResult())
        return " ".join(str(result.get("text", "")).split())

    async def transcribe(self, audio_path: Path) -> str:
        if self._model is None:
            async with self._load_lock:
                if self._model is None:
                    self._model = await asyncio.to_thread(self._load_model)
        return await asyncio.to_thread(self._transcribe_sync, Path(audio_path))


class CombinedTranscriber(Transcriber):
    """Runs whisper and (if available) Vosk; LLM merges both transcripts for accurate fields."""

    def __init__(self, settings: Settings):
        self.whisper = FasterWhisperTranscriber(settings)
        self.vosk: VoskTranscriber | None = None
        if settings.use_vosk and Path(settings.vosk_model_dir).exists():
            self.vosk = VoskTranscriber(settings)
        else:
            logger.warning("Vosk model is not available; using whisper only")

    async def transcribe_detailed(self, audio_path: Path) -> VoiceResult:
        whisper_text = ""
        vosk_text = ""
        try:
            whisper_text = (await self.whisper.transcribe(audio_path)).strip()
        except Exception as exc:  # noqa: BLE001
            logger.error("Whisper transcription failed: %s", type(exc).__name__)
        if self.vosk is not None:
            try:
                vosk_text = (await self.vosk.transcribe(audio_path)).strip()
            except Exception as exc:  # noqa: BLE001
                logger.error("Vosk transcription failed: %s", type(exc).__name__)
        if whisper_text and vosk_text:
            alt = None if vosk_text.lower() == whisper_text.lower() else vosk_text
            return VoiceResult(text=whisper_text, alt_text=alt)
        if whisper_text:
            return VoiceResult(text=whisper_text, alt_text=None)
        if vosk_text:
            return VoiceResult(text=vosk_text, alt_text=None)
        raise RuntimeError("no transcript produced")

    async def transcribe(self, audio_path: Path) -> str:
        return (await self.transcribe_detailed(audio_path)).text
