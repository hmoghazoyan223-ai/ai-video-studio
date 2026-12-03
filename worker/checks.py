"""Проверки ролика: длина, кадр, звук, чёрные/застывшие кадры, речь (Whisper)."""
import difflib
import logging
import re
import threading
import unicodedata
from pathlib import Path

from . import config, media

log = logging.getLogger("checks")
_whisper = None
_whisper_lock = threading.Lock()


def technical(path: Path, *, expect_seconds: float, tolerance: float, size=None) -> list:
    """Список проблем (пустой — всё хорошо)."""
    issues = []
    info = media.probe(path)
    if abs(info["video_duration"] - expect_seconds) > tolerance:
        issues.append(f"длина {info['video_duration']:.2f} с вместо {expect_seconds:.2f} с")
    if size and (info["width"], info["height"]) != size:
        issues.append(f"кадр {info['width']}x{info['height']} вместо {size[0]}x{size[1]}")
    if not info["has_audio"]:
        issues.append("нет звука")
    else:
        vol = mean_volume(path)
        if vol is not None and vol < -50:
            issues.append(f"звук почти пустой ({vol:.0f} dB)")
    issues += black_or_frozen(path)
    return issues


def mean_volume(path: Path):
    out = media.run("-i", path, "-vn", "-af", "volumedetect", "-f", "null", "-", capture=True)
    m = re.search(r"mean_volume:\s*(-?[\d.]+) dB", out)
    return float(m.group(1)) if m else None


def black_or_frozen(path: Path) -> list:
    out = media.run("-i", path, "-an", "-vf", "blackdetect=d=0.5:pic_th=0.98,freezedetect=n=-60dB:d=3",
                    "-f", "null", "-", capture=True)
    issues = []
    if "black_start" in out:
        issues.append("есть чёрные кадры")
    if "freeze_start" in out:
        issues.append("видео застывает больше чем на 3 с")
    return issues


def _model():
    global _whisper
    with _whisper_lock:
        if _whisper is None:
            from faster_whisper import WhisperModel
            try:
                _whisper = WhisperModel(config.WHISPER_MODEL, device="cuda", compute_type="float16")
                log.info("Whisper на GPU")
            except Exception as e:  # нет библиотек CUDA 12 для ctranslate2 — считаем на CPU
                log.info("Whisper на CPU (%s)", str(e)[:120])
                _whisper = WhisperModel(config.WHISPER_MODEL, device="cpu", compute_type="int8")
        return _whisper


def _audio_16k(path: Path):
    """Звук клипа как массив float32 16 кГц моно. Декодирует ffmpeg, а не PyAV:
    версия PyAV из ComfyUI несовместима с декодером faster-whisper."""
    import subprocess
    import numpy as np
    p = subprocess.run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-i", str(path), "-vn",
                        "-ac", "1", "-ar", "16000", "-f", "f32le", "-"], capture_output=True)
    if p.returncode != 0:
        raise media.MediaError(f"ffmpeg (звук): {p.stderr.decode(errors='replace')[-500:]}")
    return np.frombuffer(p.stdout, dtype=np.float32)


def transcribe(path: Path, language: str) -> list:
    """Слова со временем: [{"w": "Вы", "start": 0.42, "end": 0.58}, ...]"""
    lang = config.LANG_CODES.get(language.strip().lower(), language.strip().lower()[:2])
    segments, _ = _model().transcribe(_audio_16k(path), language=lang, word_timestamps=True, vad_filter=False, beam_size=5)
    words = []
    for seg in segments:
        for w in seg.words or []:
            text = w.word.strip()
            if text:
                words.append({"w": text, "start": round(w.start, 3), "end": round(w.end, 3)})
    return words


def normalize(text: str) -> list:
    text = unicodedata.normalize("NFD", text.lower())
    text = "".join(ch for ch in text if unicodedata.category(ch) != "Mn")  # убирает знаки ударения
    text = unicodedata.normalize("NFC", text).replace("ё", "е")
    return re.findall(r"\w+", text)


def speech_match(expected: str, words: list) -> float:
    """Доля слов сценария, которые прозвучали (в правильном порядке)."""
    exp = normalize(expected)
    if not exp:
        return 1.0
    heard = normalize(" ".join(w["w"] for w in words))
    sm = difflib.SequenceMatcher(a=exp, b=heard, autojunk=False)
    matched = sum(b.size for b in sm.get_matching_blocks())
    return round(matched / len(exp), 3)
