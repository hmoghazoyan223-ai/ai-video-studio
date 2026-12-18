"""Один ролик: картинки → часть 1 → часть 2 → склейка → проверки → слова → загрузка.
Задание без part2 — ролик из одной части: часть 1 → проверки → слова → загрузка, без продолжения и склейки.
Брак переделывается сразу: новый seed. Воркфлоу задания — поле workflow (fasth3 по умолчанию, h3_i2v — полная H3)."""
import base64
import logging
import math
import random
import shutil
import time
from pathlib import Path

import requests

from . import checks, config, media, storage, workflows
from .comfy import ComfyError

log = logging.getLogger("pipeline")
DEFAULTS = {1: (362, 15.0), 2: (124, 5.0)}
SINGLE_FRAMES = range(56, 363, 17)  # длины ролика из одной части: сетка 17k+5


class JobError(RuntimeError):
    """Задание не выполнено. kind говорит движку, чья это проблема:
    content — ролик сгенерирован, но не прошёл проверку речи (дело в тексте или зерне);
    input   — плохое задание (нет картинки, неверный job.json);
    infra   — не сработал сам под (ComfyUI, память, модель, сбойный ролик)."""

    def __init__(self, message: str, kind: str = "input"):
        super().__init__(message)
        self.kind = kind


def validate(job: dict) -> dict:
    """Проверяет и дополняет задание. Ошибка — сразу 400, GPU не тратится."""
    if not isinstance(job, dict):
        raise JobError("задание должно быть JSON-объектом")
    if not str(job.get("story_id", "")).strip():
        raise JobError("нет story_id")
    job.setdefault("language", "Russian")
    job.setdefault("lines", [])
    parts = (1, 2) if "part2" in job else (1,)
    if "workflow" in job:
        if job["workflow"] not in workflows.STORY_WORKFLOWS:
            raise JobError(f"workflow — одно из {', '.join(workflows.STORY_WORKFLOWS)}")
        if parts != (1,):
            raise JobError("workflow задаётся только для ролика из одной части (без part2)")
    if "seed" in job and (type(job["seed"]) is not int or not 0 <= job["seed"] < 2**32):
        raise JobError("seed — целое число 0 .. 4294967295")
    if "attempts" in job and (type(job["attempts"]) is not int or not 1 <= job["attempts"] <= config.MAX_ATTEMPTS):
        raise JobError(f"attempts — целое число 1 .. {config.MAX_ATTEMPTS}")
    for n in parts:
        part = job.get(f"part{n}")
        if not isinstance(part, dict):
            raise JobError(f"нет part{n}")
        prompt = part.get("prompt", "")
        if "integrated_multimodal_description:" not in prompt:
            raise JobError(f"part{n}.prompt не в формате H3 (нет integrated_multimodal_description:)")
        if part.get("image") and not job.get("folder"):
            raise JobError(f"part{n}.image работает только с job_key (папка истории в хранилище)")
        if job.get("workflow") in workflows.TEXT_ONLY:
            if has_image(part):
                raise JobError("h3_t2v — без картинки (image / image_url / image_b64 не нужны)")
        elif n == 1 and not has_image(part):
            raise JobError("нет картинки части 1 (image, image_url или image_b64)")
        part.setdefault("frames", DEFAULTS[n][0])
        part.setdefault("seconds", DEFAULTS[n][1])
    if parts == (1,) and job["part1"]["frames"] not in SINGLE_FRAMES:
        raise JobError("part1.frames ролика из одной части — 17k+5, от 56 до 362")
    for ln in job["lines"]:
        if not isinstance(ln, dict) or ln.get("part") not in parts or not ln.get("text"):
            raise JobError("lines: каждый элемент {part: 1|2, speaker, text}")
    return job


def has_image(part: dict) -> bool:
    return bool(part.get("image") or part.get("image_url") or part.get("image_b64"))


def load_from_storage(story_id, job_key: str) -> dict:
    """Задание из папки истории: <папка>/job.json; картинки — файлы в той же папке (поле image)."""
    import json
    import tempfile
    if not job_key.endswith(".json") or ".." in job_key:
        raise JobError("job_key должен указывать на job.json в хранилище")
    with tempfile.TemporaryDirectory() as tmp:
        try:
            path = storage.download(job_key, Path(tmp) / "job.json")
            job = json.loads(path.read_text(encoding="utf-8"))
        except storage.StorageError as e:
            raise JobError(str(e))
        except ValueError as e:
            raise JobError(f"job.json не читается: {e}")
    if not isinstance(job, dict):
        raise JobError("job.json должен быть JSON-объектом")
    job["folder"] = job_key.rsplit("/", 1)[0] if "/" in job_key else ""
    job["job_key"] = job_key
    if story_id:
        job["story_id"] = story_id
    return job


def write_result(job: dict) -> None:
    """result.json в папке истории: по нему движок узнаёт итог, даже если под уже удалён."""
    import json
    if not job.get("folder"):
        return
    data = {k: job.get(k) for k in ("story_id", "job_id", "status", "result", "error", "started", "finished")}
    try:
        storage.put_text(f"{job['folder']}/result.json", json.dumps(data, ensure_ascii=False))
    except Exception as e:
        log.error("result.json не записан: %s", e)


def disk_report() -> dict:
    """Что занимает место: свободное место на томе и на диске контейнера и размеры папок (ГБ). Только чтение."""
    import subprocess

    def usage(path: str):
        try:
            u = shutil.disk_usage(path)
            return {"total_gb": round(u.total / 1e9, 1), "used_gb": round(u.used / 1e9, 1), "free_gb": round(u.free / 1e9, 1)}
        except OSError:
            return None

    def sizes(folder: Path) -> dict:
        if not folder.is_dir():
            return {}
        p = subprocess.run("du -s --block-size=1M -- * .[!.]* 2>/dev/null | sort -n", shell=True, cwd=folder,
                           capture_output=True, text=True, timeout=600)
        out = {}
        for line in p.stdout.splitlines():
            mb, _, name = line.partition("\t")
            if mb.isdigit() and int(mb) >= 50:               # мелочь меньше 50 МБ не показываем
                out[name] = round(int(mb) / 1024, 2)
        return out

    ws = Path("/workspace")
    return {
        "volume": usage("/workspace"), "container": usage("/"),
        "workspace": sizes(ws),
        "workspace_comfyui": sizes(ws / "ComfyUI"),
        "models": sizes(ws / "ComfyUI" / "models"),
        "comfy_output_temp": {n: sizes(config.COMFY_DIR / n) for n in ("output", "temp", "input")},
        "model_files": big_files(ws / "ComfyUI" / "models"),
        "other_models": big_files(ws / "models"),
        "clean": clean_state,
    }


# Что разрешено удалять с тома по запросу. Только эти имена — произвольный путь передать нельзя.
CLEAN_TARGETS = {
    "venv": Path("/workspace/venv"),        # старое окружение Python от ручной установки; контейнер использует своё
    "cache": Path("/workspace/.cache"),     # кэш pip и загрузок
}
clean_state: dict = {"running": False, "done": [], "errors": []}


def clean_volume(names: list) -> None:
    """Удаляет разрешённые папки с тома. Запускается в отдельном потоке: на сетевом диске это минуты."""
    clean_state.update(running=True, done=[], errors=[])
    try:
        for name in names:
            path = CLEAN_TARGETS[name]
            try:
                if path.is_dir() and not path.is_symlink():
                    shutil.rmtree(path)
                clean_state["done"].append(name)
                log.info("с тома удалено: %s", path)
            except OSError as e:
                clean_state["errors"].append(f"{name}: {e}")
                log.error("не удалено %s: %s", path, e)
    finally:
        clean_state["running"] = False


def clean_volume_on_start() -> list:
    """При старте: если на томе остались лишние папки, удаляет их в фоне. Возвращает, что начато."""
    names = [n for n, path in CLEAN_TARGETS.items() if path.is_dir() and not path.is_symlink()]
    if names and config.CLEAN_VOLUME_ON_START and not clean_state["running"]:
        import threading
        threading.Thread(target=clean_volume, args=(names,), daemon=True).start()
        return names
    return []


def big_files(folder: Path, min_gb: float = 1.0) -> dict:
    """Файлы от min_gb в папке (с подпапками): относительный путь -> ГБ."""
    out = {}
    if folder.is_dir():
        for f in folder.rglob("*"):
            try:
                if f.is_file() and not f.is_symlink() and f.stat().st_size >= min_gb * 1024 ** 3:
                    out[str(f.relative_to(folder))] = round(f.stat().st_size / 1024 ** 3, 2)
            except OSError:
                pass
    return dict(sorted(out.items(), key=lambda kv: -kv[1]))


def cleanup_after_job(comfy=None) -> int:
    """Уборка после задания: ролик уже в хранилище, на поде он больше не нужен.
    Удаляет всё из output и temp ComfyUI и логи старше LOG_KEEP_DAYS. Возвращает число освобождённых байт.
    Модели, workflow и файлы заданий не трогает. Никогда не падает."""
    freed = 0
    for name in ("output", "temp"):
        folder = config.COMFY_DIR / name
        if not folder.is_dir():
            continue
        for item in folder.iterdir():
            try:
                if item.is_dir() and not item.is_symlink():
                    freed += sum(f.stat().st_size for f in item.rglob("*") if f.is_file())
                    shutil.rmtree(item, ignore_errors=True)
                else:
                    freed += item.stat().st_size
                    item.unlink(missing_ok=True)
            except OSError as e:
                log.warning("уборка: %s не удалён: %s", item, e)
    if config.LOG_DIR.is_dir():
        limit = time.time() - config.LOG_KEEP_DAYS * 86400
        for item in config.LOG_DIR.glob("*.log"):
            try:
                if item.stat().st_mtime < limit:
                    freed += item.stat().st_size
                    item.unlink(missing_ok=True)
            except OSError:
                pass
    if comfy is not None:
        comfy.clear_history()
    return freed


def process(job: dict, report, comfy, comfy_proc) -> dict:
    t0 = time.time()
    work = config.WORK_DIR / job["job_id"]
    shutil.rmtree(work, ignore_errors=True)
    work.mkdir(parents=True)
    try:
        if "part2" not in job:
            return _process_single(job, work, t0, report, comfy, comfy_proc)
        img1 = media.prepare_image(_fetch_image(job, 1, work / "src1"), work / "start1.png")
        clip1, meta1 = _make_part(1, job, img1, work, report, comfy, comfy_proc)

        continues = not has_image(job["part2"])
        if continues:
            img2 = media.last_frame(clip1, work / "start2.png")
        else:
            img2 = media.prepare_image(_fetch_image(job, 2, work / "src2"), work / "start2.png")
        # часть 2 в итоговом ролике обрезается на 20,00 с — речь должна закончиться раньше
        offset = media.probe(clip1)["video_duration"] - (1 / config.FPS if continues else 0)
        speech_until = config.TOTAL_SECONDS - offset + (1 / config.FPS if continues else 0) - 0.05
        clip2, meta2 = _make_part(2, job, img2, work, report, comfy, comfy_proc, speech_until=speech_until)

        report(stage="checking")
        final = media.concat(clip1, clip2, work / "final.mp4", part2_continues=continues)
        issues = checks.technical(final, expect_seconds=config.TOTAL_SECONDS, tolerance=0.05,
                                  size=(config.OUT_W, config.OUT_H))
        if issues:
            raise JobError("итоговый ролик: " + "; ".join(issues), kind="infra")

        words = meta1.pop("words") + [
            {"w": w["w"], "start": round(w["start"] + offset, 3), "end": round(w["end"] + offset, 3)}
            for w in meta2.pop("words")
        ]
        words = [w for w in words if w["start"] < config.TOTAL_SECONDS]
        all_text = " ".join(ln["text"] for ln in job["lines"])

        report(stage="uploading")
        up = storage.upload(final, _result_key(job))
        info = media.probe(final)
        return {
            "video_url": up["url"], "url_expires": up["url_expires"], "key": up["key"], "bucket": up["bucket"],
            "duration": round(info["duration"], 3), "width": info["width"], "height": info["height"],
            "part1": meta1, "part2": meta2,
            "speech_match": checks.speech_match(all_text, words) if config.CHECK_SPEECH else None,
            "words": words,
            "seconds_total": round(time.time() - t0),
        }
    finally:
        shutil.rmtree(work, ignore_errors=True)


def _result_key(job: dict) -> str:
    return f"{job['folder']}/raw.mp4" if job.get("folder") else (job.get("key") or f"{config.R2_PREFIX}/{job['story_id']}.mp4")


def single_sizes(width: int, height: int) -> tuple:
    """Кадр генерации и итоговый кадр ролика из одной части по стартовой картинке.
    Вертикальная — как у историй (9:16). Квадратная или горизонтальная — её пропорции при той же площади."""
    if height > width:
        return (config.GEN_W, config.GEN_H), (config.OUT_W, config.OUT_H)
    ratio, area = width / height, config.GEN_W * config.GEN_H
    gen = tuple(round(math.sqrt(area * r) / 32) * 32 for r in (ratio, 1 / ratio))
    return gen, (round(config.OUT_W * ratio / 2) * 2, config.OUT_W)


def _process_single(job: dict, work: Path, t0: float, report, comfy, comfy_proc) -> dict:
    if job.get("workflow") in workflows.TEXT_ONLY:  # текст в видео: картинки нет
        gen, out = workflows.SIZES[job["workflow"]], (config.OUT_W, config.OUT_H)
        image = None
    else:
        src = _fetch_image(job, 1, work / "src1")
        picture = media.probe(src)
        gen, out = single_sizes(picture["width"], picture["height"])
        if job.get("workflow") in workflows.SIZES:  # полная H3: свой кадр, всегда вертикальный итог
            gen, out = workflows.SIZES[job["workflow"]], (config.OUT_W, config.OUT_H)
        image = media.prepare_image(src, work / "start1.png", gen)
    seconds = job["part1"]["frames"] / config.FPS
    # воркфлоу с узлом длительности считает кадры из секунд: даём точные, а не округлённые вверх из задания
    clip, meta = _make_part(1, job, image, work, report, comfy, comfy_proc, size=gen, seconds=seconds)

    report(stage="checking")
    final = media.finish(clip, work / "final.mp4", out, seconds)
    issues = checks.technical(final, expect_seconds=seconds, tolerance=0.05, size=out)
    if issues:
        raise JobError("итоговый ролик: " + "; ".join(issues), kind="infra")
    words = [w for w in meta.pop("words") if w["start"] < seconds]
    all_text = " ".join(ln["text"] for ln in job["lines"])

    report(stage="uploading")
    up = storage.upload(final, _result_key(job))
    info = media.probe(final)
    return {
        "video_url": up["url"], "url_expires": up["url_expires"], "key": up["key"], "bucket": up["bucket"],
        "duration": round(info["duration"], 3), "width": info["width"], "height": info["height"],
        "part1": meta,
        "speech_match": checks.speech_match(all_text, words) if config.CHECK_SPEECH else None,
        "words": words,
        "seconds_total": round(time.time() - t0),
    }


def _fetch_image(job: dict, n: int, dst: Path) -> Path:
    part = job[f"part{n}"]
    if part.get("image"):
        name = str(part["image"])
        if "/" in name or ".." in name:
            raise JobError(f"part{n}.image — имя файла в папке истории, без пути")
        try:
            return storage.download(f"{job['folder']}/{name}", dst)
        except storage.StorageError as e:
            raise JobError(str(e))
    if part.get("image_b64"):
        dst.write_bytes(base64.b64decode(part["image_b64"]))
        return dst
    r = requests.get(part["image_url"], timeout=60)
    if not r.ok:
        raise JobError(f"картинка не скачалась ({r.status_code}): {part['image_url']}")
    dst.write_bytes(r.content)
    return dst


def _make_part(n, job, image: Path, work: Path, report, comfy, comfy_proc, speech_until=None, size=None, seconds=None):
    part = job[f"part{n}"]
    expected = " ".join(ln["text"] for ln in job["lines"] if ln["part"] == n)
    name = job.get("workflow") or "fasth3"
    attempts = job.get("attempts") or config.MAX_ATTEMPTS
    timeout = (config.H3I2V_TIMEOUT_MIN if name in workflows.IMAGE_ONLY else config.PART_TIMEOUT_MIN) * 60
    image_name = None
    issues = []
    kind = "infra"
    for attempt in range(1, attempts + 1):
        report(stage=f"part{n}" if attempt == 1 else "retry", part=n, attempt=attempt)
        seed = job["seed"] if attempt == 1 and "seed" in job else random.randint(1, 2**31 - 1)
        t_part = time.time()
        try:
            if image_name is None and image is not None:
                image_name = comfy.upload_image(image)
            wf, mapping = workflows.load(name)
            filled = workflows.fill(wf, mapping, prompt=part["prompt"], image=image_name,
                                    frames=part["frames"], seconds=seconds or part["seconds"], seed=seed, size=size)
            comfy.use(name)
            clip = comfy.run(filled, work / f"part{n}_a{attempt}.mp4", timeout)
        except ComfyError as e:
            issues = [str(e)]
            kind = "infra"
            log.warning("часть %d, попытка %d: %s", n, attempt, e)
            if not comfy_proc.alive() or "дольше" in str(e) or not comfy.ready():
                comfy_proc.restart()
                comfy.wait_ready()
                image_name = None  # после перезапуска картинку загружаем заново
            continue

        issues = checks.technical(clip, expect_seconds=part["frames"] / config.FPS, tolerance=0.3)
        kind = "infra" if issues else "content"   # битый ролик — вопрос к поду; дальше идут проверки речи
        words, match = [], None
        if not issues and config.CHECK_SPEECH:
            words = checks.transcribe(clip, job["language"])
            if expected:
                match = checks.speech_match(expected, words)
                if match < config.SPEECH_MATCH_MIN:
                    issues.append(f"речь совпала на {match:.0%} (нужно {config.SPEECH_MATCH_MIN:.0%})")
            if speech_until and words and words[-1]["end"] > speech_until:
                issues.append(f"речь заканчивается на {words[-1]['end']:.2f} с — попадёт под обрезку ({speech_until:.2f} с)")
        if not issues:
            meta = {"model": name, "seed": seed, "attempt": attempt, "speech_match": match,
                    "seconds": round(time.time() - t_part), "words": words}
            if name == "h3_i2v":
                meta.update(workflow=name, source="image")
            elif name == "h3_t2v":
                meta.update(workflow=name, source="text")
            return clip, meta
        log.warning("часть %d, попытка %d — брак: %s", n, attempt, "; ".join(issues))
    raise JobError(f"часть {n} не прошла проверку за {attempts} попытки: {'; '.join(issues)}", kind=kind)
