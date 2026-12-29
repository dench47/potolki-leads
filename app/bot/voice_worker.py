"""Short-lived subprocess: transcribe one audio file with faster-whisper and print text to stdout."""
from __future__ import annotations

import sys
from pathlib import Path

from app.config import get_settings


def main() -> int:
    if len(sys.argv) < 2:
        print("usage: python -m app.bot.voice_worker <audio_file>", file=sys.stderr)
        return 2
    from faster_whisper import WhisperModel

    settings = get_settings()
    model = WhisperModel(
        settings.whisper_model,
        device=settings.whisper_device,
        compute_type=settings.whisper_compute_type,
        download_root=str(Path(settings.whisper_models_dir)),
    )
    segments, _info = model.transcribe(
        sys.argv[1],
        language="ru",
        vad_filter=True,
        beam_size=1,
    )
    parts = [segment.text.strip() for segment in segments if segment.text and segment.text.strip()]
    sys.stdout.write(" ".join(" ".join(parts).split()))
    return 0


if __name__ == "__main__":
    sys.exit(main())
