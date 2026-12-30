#!/usr/bin/env python3
"""Download local speech recognition models ahead of time.

Models:
  - faster-whisper (small/int8) for readable Russian transcriptions
  - Vosk small Russian model for accurate names and dictated digits
"""
from __future__ import annotations

import sys
import urllib.request
import zipfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.config import get_settings  # noqa: E402

VOSK_URL = "https://alphacephei.com/vosk/models/vosk-model-small-ru-0.22.zip"


def ensure_vosk_model(models_dir: Path, vosk_dir: Path) -> None:
    if vosk_dir.exists():
        print(f"Vosk модель уже на месте: {vosk_dir}")
        return
    models_dir.mkdir(parents=True, exist_ok=True)
    zip_path = models_dir / "vosk-model-small-ru-0.22.zip"
    print(f"Скачиваю Vosk модель в {zip_path} ...")
    urllib.request.urlretrieve(VOSK_URL, zip_path)
    with zipfile.ZipFile(zip_path) as archive:
        archive.extractall(models_dir)
    zip_path.unlink(missing_ok=True)
    print(f"Vosk модель готова: {vosk_dir}")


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
    print("Whisper модель готова.")
    if settings.use_vosk:
        ensure_vosk_model(models_dir, Path(settings.vosk_model_dir))
    return 0


if __name__ == "__main__":
    sys.exit(main())
