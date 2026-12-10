"""Задание kind="ref2v": тот же ролик в другом облике (MiniMax H3 reference-to-video, локальные веса).

Формат задания и ответов — docs/VARIANTS_CONTRACT.md, остальное — docs/REF2V.md. Промпт берётся из задания как есть: воркер сам
не пишет и не дополняет ни слова. Звук — из исходного ролика. Кадр, частота кадров и длина — как у исходного.
Путь обычных заданий (pipeline.py) этот модуль не затрагивает.
"""
import json
import logging
import math
import shutil
import subprocess
import time
from fractions import Fraction
from pathlib import Path

from . import config, media, storage, workflows
from .comfy import ComfyError
from .pipeline import JobError

log = logging.getLogger("ref2v")

KIND = "ref2v"
MAX_SECONDS = 15.0
SECONDS_SLACK = 0.1          # ролик «ровно 15 с» из-за округления кадров может быть чуть длиннее
MODEL_FPS = 24               # H3 читает референс как 24 кадра/с и генерирует с той же частотой
MAX_FRAMES = 362             # 15 с на сетке 17k+5

# узлы workflows/ref2v.json, в которые подставляются значения
NODE_H3, NODE_NOISE, NODE_VIDEO, NODE_SAVE = "10", "11", "20", "31"
NODE_SCHEDULER, NODE_GUIDER, NODE_ZERO = "13", "14", "17"

# Наборы настроек. fast — официальный шаблон FastH3 OmniRef, full — базовая модель ref2va.
# resolution — короткая сторона кадра генерации; итоговый ролик всё равно в кадре исходного.
PRESETS = {
    "fast": {"workflow": "ref2v_fast", "model": "fasth3_omniref_8step_pruned_int8_convrot.safetensors",
             "steps": 8, "resolution": 544, "cfg": 1.0},
    "full": {"workflow": "ref2v", "model": "minimax_h3_ref2va_pruned_int8_convrot.safetensors",
             "steps": 20, "resolution": 768, "cfg": 1.0},
}
DEFAULT_PRESET = "fast"
STEPS_RANGE, RESOLUTION_RANGE, CFG_RANGE = (4, 50), (384, 768), (1.0, 5.0)

# (папки ComfyUI, имя файла) — первая папка основная, остальные её старые названия
# общие для обоих наборов; файл диффузионной модели берётся из PRESETS
MODELS = (
    (("text_encoders", "clip"), "qwen3vl_32b_minimax_h3_nvfp4_awq.safetensors"),
    (("vae",), "minimax_h3_video_vae_int8_convrot.safetensors"),
    (("vae",), "minimax_h3_audio_vae_fp32.safetensors"),
)


def models_for(preset: str) -> tuple:
    return ((("diffusion_models", "unet"), PRESETS[preset]["model"]), *MODELS)


def missing_models(preset: str = DEFAULT_PRESET) -> list:
    """Чего не хватает на томе: ["diffusion_models/<файл>", ...]."""
    root = config.COMFY_DIR / "models"
    return [f"{folders[0]}/{name}" for folders, name in models_for(preset)
            if not any((root / f / name).is_file() for f in folders)]


def settings(job: dict) -> dict:
    """Набор настроек задания: preset (по умолчанию fast) и необязательные steps, resolution, cfg поверх него."""
    preset = job.get("preset") or DEFAULT_PRESET
    if preset not in PRESETS:
        raise JobError(f"ref2v: preset — {' или '.join(PRESETS)}")
    out = {"preset": preset, **PRESETS[preset]}
    out.update({k: job[k] for k in ("steps", "resolution", "cfg") if job.get(k) is not None})
    lo, hi = STEPS_RANGE
    if type(out["steps"]) is not int or not lo <= out["steps"] <= hi:
        raise JobError(f"ref2v: steps — целое число {lo} .. {hi}")
    lo, hi = RESOLUTION_RANGE
    if type(out["resolution"]) is not int or not lo <= out["resolution"] <= hi or out["resolution"] % 32:
        raise JobError(f"ref2v: resolution — короткая сторона кадра, {lo} .. {hi}, кратно 32")
    lo, hi = CFG_RANGE
    if type(out["cfg"]) not in (int, float) or not lo <= out["cfg"] <= hi:
        raise JobError(f"ref2v: cfg — число {lo:g} .. {hi:g}")
    return out


def missing_message(missing: list) -> str:
    files = "; ".join(f"/workspace/ComfyUI/models/{m}" for m in missing)
    return f"ref2v недоступен: нет файла модели на томе: {files}"


def validate(job: dict) -> dict:
    """Проверяет задание по docs/VARIANTS_CONTRACT.md. Ошибка — сразу 400, GPU не тратится."""
    if job.get("kind") != KIND:
        raise JobError(f"неизвестный kind: {job.get('kind')}")
    if not str(job.get("story_id", "")).strip():
        raise JobError("нет story_id")
    if not str(job.get("job_key", "")).endswith(".job.json"):
        raise JobError("ref2v: задание передаётся через job_key, который кончается на .job.json")
    for field in ("source_key", "result_key"):
        key = job.get(field)
        if not isinstance(key, str) or not key.strip():
            raise JobError(f"ref2v: нет {field}")
        if key.startswith("/") or "\\" in key or ".." in key.split("/"):
            raise JobError(f"ref2v: {field} — ключ в хранилище без «..», обратных слэшей и ведущего «/»")
    if not job["result_key"].endswith(".mp4"):
        raise JobError("ref2v: result_key должен заканчиваться на .mp4")
    if job["result_key"] == job["source_key"]:
        raise JobError("ref2v: result_key совпадает с source_key — исходный ролик был бы перезаписан")
    if not isinstance(job.get("prompt"), str) or not job["prompt"].strip():
        raise JobError("ref2v: нет prompt")
    seed = job.get("seed")
    if type(seed) is not int or not 1 <= seed <= 2147483647:
        raise JobError("ref2v: seed — целое число 1 .. 2147483647")
    length = job.get("length_s")
    if type(length) not in (int, float) or not 0 < length <= MAX_SECONDS:
        raise JobError(f"ref2v: length_s — число секунд, не больше {MAX_SECONDS:.0f}")
    settings(job)
    return job


def write_result(job: dict, state: dict) -> None:
    """<n>.result.json рядом с <n>.job.json: то же, что отвечает GET /jobs/<id>."""
    key = job["job_key"].removesuffix(".job.json") + ".result.json"
    try:
        storage.put_text(key, json.dumps(state, ensure_ascii=False))
    except Exception as e:
        log.error("%s не записан: %s", key, e)


# --- видео ---
def _ffprobe(path: Path, *args) -> dict:
    p = subprocess.run(["ffprobe", "-v", "error", "-print_format", "json", *args, str(path)],
                       capture_output=True, text=True)
    if p.returncode != 0:
        raise media.MediaError(f"ffprobe: {p.stderr[-500:]}")
    return json.loads(p.stdout)


def _fraction(text) -> Fraction:
    try:
        return Fraction(str(text).replace(":", "/"))
    except (ValueError, ZeroDivisionError):
        return Fraction(0)


def inspect(path: Path) -> dict:
    """Кадр (с учётом поворота), частота кадров, число кадров, длина и звук ролика."""
    data = _ffprobe(path, "-count_packets", "-show_streams", "-show_format")
    streams = data.get("streams", [])
    v = next((s for s in streams if s.get("codec_type") == "video"
              and not s.get("disposition", {}).get("attached_pic")), None)
    if not v:
        raise media.MediaError("в файле нет видеопотока")
    a = next((s for s in streams if s.get("codec_type") == "audio"), None)
    width, height = int(v["width"]), int(v["height"])
    sar = _fraction(v.get("sample_aspect_ratio")) or Fraction(1)
    rotation = next((int(d["rotation"]) for d in v.get("side_data_list", []) if "rotation" in d), 0)
    if rotation % 180:  # ffmpeg при декодировании поворачивает кадр сам
        width, height, sar = height, width, 1 / sar
    fps = _fraction(v.get("avg_frame_rate")) or _fraction(v.get("r_frame_rate"))
    if fps <= 0:
        raise media.MediaError("не определяется частота кадров")
    seconds = float(v.get("duration") or 0)
    frames = round(seconds * fps) if seconds else int(v.get("nb_read_packets") or 0)
    if frames < 1:
        raise media.MediaError("в ролике нет кадров")
    return {"width": width, "height": height, "sar": sar, "fps": fps, "frames": frames,
            "seconds": float(frames / fps), "audio": a.get("codec_name") if a else None}


def canvas(width: int, height: int, short: int = 768) -> tuple:
    """Размер генерации: правило adapt_canvas узла ComfyUI (кратно 32), при short=768 — совпадает с ним.
    Узел не увеличивает референс, поэтому меньший short уменьшает и токены референса."""
    ratio = width / height
    w, h = (short * ratio, short) if ratio >= 1 else (short, short / ratio)
    area = short * short * 1344 / 768
    if w * h > area:
        s = math.sqrt(area / (w * h))
        w, h = w * s, h * s
    return max(32, round(w / 32) * 32), max(32, round(h / 32) * 32)


def model_frames(seconds: float) -> int:
    """Число кадров на 24 кадра/с, округлённое вверх до сетки 17k+5."""
    n = max(5, math.ceil(seconds * MODEL_FPS - 0.01))
    return min(MAX_FRAMES, n + (5 - n) % 17)


def make_reference(src: Path, dst: Path, info: dict, size: tuple, frames: int) -> Path:
    """Копия для модели: 24 кадра/с, размер генерации, ровно frames кадров (хвост — повтор последнего).
    Без повтора узел обрезал бы референс вниз до сетки 17k+5 и конец ролика остался бы без образца."""
    w, h = size
    args = ["-i", src, "-map", "0:v:0",
            "-vf", f"fps={MODEL_FPS},scale={w}:{h}:flags=lanczos,setsar=1,tpad=stop_mode=clone:stop_duration=2",
            "-frames:v", frames, "-c:v", "libx264", "-crf", "10", "-preset", "veryfast", "-pix_fmt", "yuv420p"]
    if info["audio"]:
        args += ["-map", "0:a:0", "-c:a", "aac", "-b:a", "256k", "-t", f"{frames / MODEL_FPS:.4f}"]
    media.run(*args, dst)
    return dst


def assemble(generated: Path, source: Path, dst: Path, info: dict) -> Path:
    """Итог: картинка модели в кадре, частоте и длине исходного ролика + его звуковая дорожка."""
    fps, frames = info["fps"], info["frames"]
    sar = info["sar"]
    args = ["-i", generated, "-i", source, "-map", "0:v:0",
            "-vf", f"fps={fps.numerator}/{fps.denominator},scale={info['width']}:{info['height']}:flags=lanczos,"
                   f"setsar={sar.numerator}/{sar.denominator},tpad=stop_mode=clone:stop_duration=2",
            "-frames:v", frames, "-c:v", "libx264", "-crf", "18", "-preset", "veryfast", "-pix_fmt", "yuv420p"]
    if info["audio"]:
        # AAC и MP3 переносятся без перекодирования; остальное mp4 не принимает как есть
        codec = ["copy"] if info["audio"] in ("aac", "mp3") else ["aac", "-b:a", "256k"]
        args += ["-map", "1:a:0", "-c:a", *codec, "-t", f"{float((frames + Fraction(1, 2)) / fps):.4f}"]
    media.run(*args, "-movflags", "+faststart", dst)
    return dst


def fill(wf: dict, *, prompt: str, video: str, size: tuple, frames: int, seed: int, audio: bool,
         steps: int, cfg: float) -> dict:
    out = json.loads(json.dumps(wf))
    try:
        h3 = out[NODE_H3]["inputs"]
        h3.update(prompt=prompt, width=size[0], height=size[1], length=frames)
        if not audio:
            h3.pop("ref_video_audios.ref_video_audio_0", None)
        out[NODE_NOISE]["inputs"]["noise_seed"] = seed
        out[NODE_VIDEO]["inputs"]["file"] = video
        out[NODE_SCHEDULER]["inputs"]["steps"] = steps
        out[NODE_SAVE]["inputs"]["video"]  # узел результата должен быть на месте
        if cfg > 1:  # два прохода на шаг; «негатив» — обнулённый текст того же задания, своего текста нет
            guider = out[NODE_GUIDER]
            out[NODE_ZERO] = {"class_type": "ConditioningZeroOut", "inputs": {"conditioning": [NODE_H3, 0]}}
            out[NODE_GUIDER] = {"class_type": "CFGGuider", "inputs": {
                "model": guider["inputs"]["model"], "positive": [NODE_H3, 0], "negative": [NODE_ZERO, 0], "cfg": cfg}}
    except KeyError as e:
        raise workflows.WorkflowError(f"в воркфлоу ref2v нет узла или поля {e}")
    return out


def _load_workflow(name: str) -> dict:
    path = workflows.path_for(name)
    if not path:
        raise workflows.WorkflowError(f"нет воркфлоу {name}.json")
    return workflows.unwrap(json.loads(path.read_text(encoding="utf-8")))


def _generate(workflow: str, timeout_min: int, wf_args: dict, reference: Path, out: Path, job_id: str,
              comfy, comfy_proc, report) -> Path:
    """Генерация. Повтор (с тем же seed) — только если ComfyUI упал или перестал отвечать."""
    for attempt in (1, 2):
        report(stage="generating" if attempt == 1 else "retry", attempt=attempt)
        uploaded = None
        try:
            uploaded = comfy.upload_video(reference, f"{job_id}.mp4")
            wf = fill(_load_workflow(workflow), video=uploaded, **wf_args)
            return comfy.run(wf, out, timeout_min * 60, output_node=NODE_SAVE)
        except ComfyError as e:
            log.warning("ref2v, попытка %d: %s", attempt, e)
            died = not comfy_proc.alive() or not comfy.ready()
            if died or "дольше" in str(e):
                comfy_proc.restart()
                comfy.wait_ready()
            if attempt == 2 or not died:
                raise JobError(str(e), kind="infra")
        finally:
            if uploaded:
                (config.COMFY_DIR / "input" / uploaded).unlink(missing_ok=True)


def process(job: dict, report, comfy, comfy_proc) -> dict:
    t0 = time.time()
    s = settings(job)
    missing = missing_models(s["preset"])
    if missing:
        raise JobError(missing_message(missing), kind="infra")
    work = config.WORK_DIR / job["job_id"]
    shutil.rmtree(work, ignore_errors=True)
    work.mkdir(parents=True)
    try:
        try:
            source = storage.download(job["source_key"], work / "source.mp4")
            info = inspect(source)
        except (storage.StorageError, media.MediaError, ValueError) as e:
            raise JobError(f"исходный ролик: {e}")
        if info["seconds"] > MAX_SECONDS + SECONDS_SLACK:
            raise JobError(f"исходный ролик длиннее {MAX_SECONDS:.0f} с: {info['seconds']:.2f} с")
        # length_s — целевая длина: обычно это длина источника; длиннее источника ролик не делаем
        info["frames"] = min(info["frames"], max(1, round(job["length_s"] * info["fps"])))
        info["seconds"] = float(info["frames"] / info["fps"])
        if info["width"] % 2 or info["height"] % 2:
            raise JobError(f"нечётный кадр {info['width']}x{info['height']}: такой размер в mp4 (yuv420p) не сохранить")

        size = canvas(info["width"], info["height"], s["resolution"])
        frames = model_frames(info["seconds"])
        reference = make_reference(source, work / "reference.mp4", info, size, frames)
        log.info("ref2v: preset %s, %d шагов, cfg %s, %dx%d, %d кадров",
                 s["preset"], s["steps"], s["cfg"], *size, frames)
        timeout_min = config.REF2V_TIMEOUT_MIN if s["preset"] == "fast" else config.REF2V_FULL_TIMEOUT_MIN
        t_gen = time.time()
        generated = _generate(s["workflow"], timeout_min,
                              {"prompt": job["prompt"], "size": size, "frames": frames, "seed": job["seed"],
                               "audio": bool(info["audio"]), "steps": s["steps"], "cfg": s["cfg"]},
                              reference, work / "generated.mp4", job["job_id"], comfy, comfy_proc, report)
        log.info("ref2v: генерация заняла %.0f с", time.time() - t_gen)

        report(stage="checking")
        made = inspect(generated)
        if made["seconds"] < min(info["seconds"], MAX_FRAMES / MODEL_FPS) - 0.5:
            raise JobError(f"модель вернула {made['seconds']:.2f} с вместо {info['seconds']:.2f} с", kind="infra")
        final = assemble(generated, source, work / "final.mp4", info)
        out = inspect(final)
        if (out["width"], out["height"], out["frames"]) != (info["width"], info["height"], info["frames"]):
            raise JobError(f"итог {out['width']}x{out['height']}, {out['frames']} кадров вместо "
                           f"{info['width']}x{info['height']}, {info['frames']}", kind="infra")

        report(stage="uploading")
        up = storage.upload(final, job["result_key"])
        return {
            "video_url": up["url"], "url_expires": up["url_expires"], "key": up["key"], "bucket": up["bucket"],
            "duration": round(out["seconds"], 3), "width": out["width"], "height": out["height"],
            "fps": round(float(out["fps"]), 3), "frames": out["frames"], "seed": job["seed"],
            "seconds_total": round(time.time() - t0),
        }
    finally:
        shutil.rmtree(work, ignore_errors=True)
