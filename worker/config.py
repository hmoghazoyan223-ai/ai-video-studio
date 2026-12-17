"""Все настройки воркера — из переменных окружения пода."""
import os
from pathlib import Path


def _int(name, default):
    return int(os.environ.get(name, default))


def _float(name, default):
    return float(os.environ.get(name, default))


PORT = _int("STUDIO_PORT", 8000)
TOKEN = os.environ.get("STUDIO_TOKEN", "")

COMFY_DIR = Path(os.environ.get("COMFY_DIR", "/opt/ComfyUI"))
COMFY_PORT = _int("COMFY_PORT", 8188)
COMFY_URL = os.environ.get("COMFY_URL", f"http://127.0.0.1:{COMFY_PORT}")
COMFY_PUBLIC = os.environ.get("COMFY_PUBLIC", "0") == "1"  # открыть интерфейс ComfyUI наружу (ручные сессии)
COMFY_MANAGED = os.environ.get("COMFY_MANAGED", "1") == "1"  # воркер сам запускает ComfyUI

STUDIO_DIR = Path(os.environ.get("STUDIO_DIR", "/workspace/studio"))
BUILTIN_WORKFLOWS = Path(os.environ.get("BUILTIN_WORKFLOWS", Path(__file__).resolve().parent.parent / "workflows"))
WORKFLOW_DIRS = [STUDIO_DIR / "workflows", BUILTIN_WORKFLOWS]
WORKER_VERSION = "2026-12-18.1"  # показывается в /health: у всех подов должна быть одна версия

# Несколько подов могут делить один сетевой том. У каждого своя папка заданий, иначе под после перезапуска
# подхватит и переделает чужие задания. RUNPOD_POD_ID задаёт сам RunPod.
POD_ID = "".join(c for c in os.environ.get("RUNPOD_POD_ID", "") if c.isalnum())
JOBS_DIR = STUDIO_DIR / "jobs" / POD_ID if POD_ID else STUDIO_DIR / "jobs"
WORK_DIR = Path(os.environ.get("WORK_DIR", "/tmp/studio"))
LOG_DIR = Path(os.environ.get("LOG_DIR", "/workspace/logs"))

GEN_W = _int("GEN_W", 768)
GEN_H = _int("GEN_H", 1376)
OUT_W = _int("OUT_W", 720)
OUT_H = _int("OUT_H", 1280)
FPS = _int("FPS", 24)
TOTAL_SECONDS = _float("TOTAL_SECONDS", 20.0)

MAX_ATTEMPTS = _int("MAX_ATTEMPTS", 3)
PART_TIMEOUT_MIN = _int("PART_TIMEOUT_MIN", 20)
H3I2V_TIMEOUT_MIN = _int("H3I2V_TIMEOUT_MIN", 45)   # полная H3 (workflow h3_i2v): 20,6-24,3 мин на попытку вместе с загрузкой моделей
REF2V_TIMEOUT_MIN = _int("REF2V_TIMEOUT_MIN", 60)   # лимит на генерацию ref2v, preset fast
REF2V_FULL_TIMEOUT_MIN = _int("REF2V_FULL_TIMEOUT_MIN", 85)  # preset full: 20 шагов ≈ 78 мин; предел движка — 90
SPEECH_MATCH_MIN = _float("SPEECH_MATCH_MIN", 0.85)
CHECK_SPEECH = os.environ.get("CHECK_SPEECH", "1") == "1"
WHISPER_DEVICE = os.environ.get("WHISPER_DEVICE", "auto")  # auto | cuda | cpu
WHISPER_MODEL = os.environ.get("WHISPER_MODEL", "/workspace/models/whisper/large-v3")

STORAGE = os.environ.get("STORAGE", "r2")  # r2 | local
R2_ACCOUNT_ID = os.environ.get("R2_ACCOUNT_ID", "")
R2_ACCESS_KEY_ID = os.environ.get("R2_ACCESS_KEY_ID", "")
R2_SECRET_ACCESS_KEY = os.environ.get("R2_SECRET_ACCESS_KEY", "")
R2_BUCKET = os.environ.get("R2_BUCKET", "content-engine-media")
R2_PREFIX = os.environ.get("R2_PREFIX", "studio/raw").strip("/")
R2_PUBLIC_BASE_URL = os.environ.get("R2_PUBLIC_BASE_URL", "").rstrip("/")  # пусто — подписанные ссылки
R2_URL_TTL = _int("R2_URL_TTL", 604800)  # срок подписанной ссылки, сек (максимум R2 — 7 дней)
LOCAL_STORAGE_DIR = Path(os.environ.get("LOCAL_STORAGE_DIR", "/workspace/studio/out"))

SELF_DELETE = os.environ.get("SELF_DELETE", "0") == "1"  # движок ставит 1; в ручных сессиях 0
IDLE_MINUTES = _int("IDLE_MINUTES", 15)
RUNPOD_POD_ID = os.environ.get("RUNPOD_POD_ID", "")
# Ключ для самоудаления: свой урезанный ключ, иначе ключ пода, который RunPod выдаёт сам.
SELF_DELETE_KEY = os.environ.get("STUDIO_SELF_DELETE_KEY") or os.environ.get("RUNPOD_API_KEY", "")
RUNPOD_API = os.environ.get("RUNPOD_API", "https://api.runpod.io")

LANG_CODES = {"russian": "ru", "czech": "cs", "english": "en", "ukrainian": "uk", "polish": "pl",
              "german": "de", "slovak": "sk", "armenian": "hy"}

# Уборка после каждого задания: файлы ComfyUI (output, temp) и старые логи.
CLEAN_AFTER_JOB = os.environ.get("CLEAN_AFTER_JOB", "1") == "1"
LOG_KEEP_DAYS = int(os.environ.get("LOG_KEEP_DAYS", "7"))
# При старте пода удалять с тома остатки ручной установки (venv, .cache). Модели не затрагиваются.
CLEAN_VOLUME_ON_START = os.environ.get("CLEAN_VOLUME_ON_START", "1") == "1"
