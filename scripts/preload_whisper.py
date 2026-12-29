#!/usr/bin/env python3
"""Download the faster-whisper model ahead of time so the first voice message is fast."""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.config import get_settings  # noqa: E402


def main() -> int:
    from faster_whisper import WhisperModel

    settings = get_settings()
    models_dir = Path(settings.whisper_models_dir)
    models_dir.mkdir(parents=True, exist_ok=True)
    print(f"Загружаю модель {settings.whisper_model} в {models_dir} ...")
    WhisperModel(
        settings.whisper_model,
        device=settings.whisper_device,
        compute_type=settings.whisper_compute_type,
        download_root=str(models_dir),
    )
    print("Модель готова.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
