"""Воркфлоу ComfyUI в формате API: загрузка, поиск нужных полей, подстановка значений.

Воркфлоу историй:  fasth3 — основной (FastH3 I2V); h3_i2v — полная H3 image-to-video, выбирается заданием (поле workflow).
fasth3 ищется сначала на томе (/workspace/studio/workflows/<name>.json), потом в образе (/app/workflows).
h3_i2v берётся ТОЛЬКО из образа (вместе с h3_i2v.nodes.json): общий том его не подменяет.
Поля находятся автоматически. Если автопоиск ошибся — рядом кладётся <name>.nodes.json, например:
  {"prompt": ["12", "text"], "image": ["7", "image"], "duration": ["15", "duration"], "seed": ["15", "noise_seed"]}
"""
import copy
import json
from pathlib import Path

from . import config

NAMES = ("fasth3",)                      # что можно загрузить через PUT /workflows
STORY_WORKFLOWS = ("fasth3", "h3_i2v", "h3_t2v")   # что задание может выбрать полем workflow
IMAGE_ONLY = ("h3_i2v", "h3_t2v")                 # только из образа, не с тома
TEXT_ONLY = ("h3_t2v",)                 # текст в видео: без стартовой картинки
SIZES = {"h3_i2v": (768, 1344), "h3_t2v": (768, 1344)}          # кадр генерации воркфлоу; у остальных — GEN_W x GEN_H
# загрузчики моделей: класс узла -> (поле с именем файла, папки ComfyUI; первая основная)
LOADERS = {"UNETLoader": ("unet_name", ("diffusion_models", "unet")),
           "CLIPLoader": ("clip_name", ("text_encoders", "clip")),
           "VAELoader": ("vae_name", ("vae",))}
PROMPT_KEYS = ("text", "prompt", "positive_prompt")
FRAME_KEYS = ("length", "num_frames", "frames", "video_length")
SECOND_KEYS = ("duration", "seconds", "duration_seconds")
SEED_KEYS = ("noise_seed", "seed")


class WorkflowError(RuntimeError):
    pass


def path_for(name: str):
    dirs = [config.BUILTIN_WORKFLOWS] if name.split(".")[0] in IMAGE_ONLY else config.WORKFLOW_DIRS
    for d in dirs:
        p = d / f"{name}.json"
        if p.exists():
            return p
    return None


def available():
    return [n for n in NAMES if path_for(n)]


def story_workflows():
    """Воркфлоу историй, которые есть на поде (h3_i2v — только запеченный в образ)."""
    return [n for n in STORY_WORKFLOWS if path_for(n)]


def missing_models(name: str) -> list:
    """Файлов моделей из загрузчиков воркфлоу name, которых нет в папке models: ["diffusion_models/<файл>", ...]."""
    wf, _ = load(name)
    root = config.COMFY_DIR / "models"
    out = []
    for node in wf.values():
        field, folders = LOADERS.get(node.get("class_type"), (None, None))
        file = node.get("inputs", {}).get(field) if field else None
        if file and not any((root / f / file).is_file() for f in folders):
            out.append(f"{folders[0]}/{file}")
    return out


def unwrap(data: dict) -> dict:
    """Принимает экспорт API-формата; отличает его от обычного (UI) формата."""
    if "prompt" in data and isinstance(data["prompt"], dict) and "nodes" not in data:
        data = data["prompt"]
    if "nodes" in data and "links" in data:
        raise WorkflowError("это обычный формат воркфлоу; нужен экспорт в формате API (Workflow → Export (API))")
    if not data or not all(isinstance(v, dict) and "class_type" in v for v in data.values()):
        raise WorkflowError("файл не похож на воркфлоу ComfyUI в формате API")
    return data


def detect(wf: dict) -> dict:
    """Ищет узлы для промпта, картинки, длительности, seed и размера кадра."""
    found = {}
    prompts = []
    for nid, node in wf.items():
        cls = node.get("class_type", "")
        inputs = node.get("inputs", {})
        title = str(node.get("_meta", {}).get("title", "")).lower()
        if cls == "LoadImage" and "image" in inputs:
            found.setdefault("image", [nid, "image"])
        # шаблон FastH3: длительность в отдельном узле «Float (duration)» → Math Expression → length
        if cls in ("PrimitiveFloat", "PrimitiveInt") and "duration" in title and isinstance(inputs.get("value"), (int, float)):
            found.setdefault("duration", [nid, "value"])
        if cls == "ImageScaleToTotalPixels" and isinstance(inputs.get("megapixels"), (int, float)):
            found.setdefault("megapixels", [nid, "megapixels"])
        for k, v in inputs.items():
            if k in PROMPT_KEYS and isinstance(v, str):
                prompts.append((("TextEncode" in cls or "Prompt" in cls), len(v), nid, k))
            elif k in FRAME_KEYS and isinstance(v, int):
                found.setdefault("frames", [nid, k])
            elif k in SECOND_KEYS and isinstance(v, (int, float)):
                found.setdefault("duration", [nid, k])
            elif k in SEED_KEYS and isinstance(v, int):
                found.setdefault("seed", [nid, k])
            elif k == "width" and isinstance(v, int):
                found.setdefault("width", [nid, k])
            elif k == "height" and isinstance(v, int):
                found.setdefault("height", [nid, k])
    if prompts:
        prompts.sort(reverse=True)  # сначала узлы TextEncode/Prompt, потом самый длинный текст
        found["prompt"] = [prompts[0][2], prompts[0][3]]
    return found


def mapping_for(name: str, wf: dict) -> dict:
    found = detect(wf)
    override = path_for(f"{name}.nodes")
    if override:
        found.update(json.loads(override.read_text()))
    missing = [k for k in (("prompt",) if name in TEXT_ONLY else ("prompt", "image")) if k not in found]
    if "frames" not in found and "duration" not in found:
        missing.append("frames/duration")
    if missing:
        raise WorkflowError(f"в воркфлоу {name} не найдены поля: {', '.join(missing)}; добавьте {name}.nodes.json")
    return found


def load(name: str):
    if name not in STORY_WORKFLOWS:
        raise WorkflowError(f"воркфлоу {name} не для историй: одно из {STORY_WORKFLOWS}")
    p = path_for(name)
    if not p:
        raise WorkflowError(f"нет воркфлоу {name}.json")
    wf = unwrap(json.loads(p.read_text()))
    return wf, mapping_for(name, wf)


def fill(wf: dict, mapping: dict, *, prompt: str, image: str, frames: int, seconds: float, seed: int, size=None) -> dict:
    out = copy.deepcopy(wf)

    def put(key, value):
        if key in mapping:
            nid, field = mapping[key]
            if str(nid) not in out:
                raise WorkflowError(f"узел {nid} ({key}) не найден в воркфлоу")
            out[str(nid)]["inputs"][field] = value

    put("prompt", prompt)
    put("image", image)
    put("frames", frames)
    put("duration", seconds)
    put("seed", seed)
    width, height = size or (config.GEN_W, config.GEN_H)
    put("width", width)
    put("height", height)
    put("megapixels", round(config.GEN_W * config.GEN_H / 1e6, 2))  # 768×1376 → 1.06
    return out


def save(name: str, data: dict) -> dict:
    """Сохраняет воркфлоу на том (PUT /workflows/<name>) и возвращает найденные поля."""
    if name not in NAMES:
        raise WorkflowError(f"имя воркфлоу: одно из {NAMES}")
    wf = unwrap(data)
    mapping = mapping_for(name, wf)
    d = config.WORKFLOW_DIRS[0]
    d.mkdir(parents=True, exist_ok=True)
    (d / f"{name}.json").write_text(json.dumps(wf, ensure_ascii=False, indent=1))
    return mapping
