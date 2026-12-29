from __future__ import annotations

import asyncio
import logging
import sys
from pathlib import Path

from app.config import BASE_DIR, Settings

logger = logging.getLogger(__name__)

WORKER_MODULE = "app.bot.voice_worker"


async def _run_worker_process(cmd: list[str], cwd: str, timeout: float) -> tuple[int, bytes, bytes]:
    proc = await asyncio.create_subprocess_exec(
        *cmd,
        cwd=cwd,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    try:
        stdout, stderr = await asyncio.wait_for(proc.communicate(), timeout=timeout)
    except asyncio.TimeoutError:
        proc.kill()
        await proc.wait()
        raise RuntimeError("voice worker timed out") from None
    return proc.returncode or 0, stdout, stderr


class Transcriber:
    async def transcribe(self, audio_path: Path) -> str:  # pragma: no cover
        raise NotImplementedError


class FasterWhisperTranscriber(Transcriber):
    """Local Russian speech-to-text with faster-whisper.

    Transcription runs in a short-lived subprocess so the whisper model memory
    (about 700 MB for small/int8) is returned to the system after every voice
    message and the main bot process stays small.
    """

    def __init__(self, settings: Settings, timeout_sec: float = 180.0):
        self.model_name = settings.whisper_model
        self.timeout_sec = timeout_sec
        self._lock = asyncio.Lock()

    def build_command(self, audio_path: Path) -> list[str]:
        return [sys.executable, "-m", WORKER_MODULE, str(audio_path)]

    async def transcribe(self, audio_path: Path) -> str:
        cmd = self.build_command(Path(audio_path))
        async with self._lock:
            code, stdout, stderr = await _run_worker_process(cmd, str(BASE_DIR), self.timeout_sec)
        if code != 0:
            lines = stderr.decode("utf-8", errors="replace").strip().splitlines()
            tail = lines[-1] if lines else ""
            logger.error("Voice worker failed (code %s): %s", code, tail[:200])
            raise RuntimeError(f"voice worker failed with code {code}")
        return " ".join(stdout.decode("utf-8", errors="replace").split())
