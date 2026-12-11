"""ffmpeg: подготовка картинок, последний кадр, склейка."""
import json
import subprocess
from pathlib import Path

from . import config


class MediaError(RuntimeError):
    pass


def run(*args, capture=False):
    p = subprocess.run(["ffmpeg", "-hide_banner", "-y", *map(str, args)], capture_output=True, text=True)
    if p.returncode != 0:
        raise MediaError(f"ffmpeg: {p.stderr[-1500:]}")
    return p.stderr if capture else None


def probe(path: Path) -> dict:
    p = subprocess.run(["ffprobe", "-v", "error", "-print_format", "json", "-show_streams", "-show_format", str(path)],
                       capture_output=True, text=True)
    if p.returncode != 0:
        raise MediaError(f"ffprobe: {p.stderr[-500:]}")
    data = json.loads(p.stdout)
    v = next((s for s in data["streams"] if s["codec_type"] == "video"), None)
    a = next((s for s in data["streams"] if s["codec_type"] == "audio"), None)
    if not v:
        raise MediaError("в файле нет видеопотока")
    return {
        "duration": float(data["format"].get("duration", 0)),
        "video_duration": float(v.get("duration") or data["format"].get("duration", 0)),
        "width": int(v["width"]),
        "height": int(v["height"]),
        "has_audio": a is not None,
    }


def prepare_image(src: Path, dst: Path, size=None) -> Path:
    """Обрезка по центру до кадра генерации (без растягивания лиц)."""
    w, h = size or (config.GEN_W, config.GEN_H)
    run("-i", src, "-vf", f"scale={w}:{h}:force_original_aspect_ratio=increase,crop={w}:{h}", "-frames:v", "1", dst)
    return dst


def last_frame(video: Path, dst: Path) -> Path:
    run("-sseof", "-0.2", "-i", video, "-frames:v", "1", "-update", "1", dst)
    return dst


def finish(clip: Path, out: Path, size: tuple, seconds: float) -> Path:
    """Итог ролика из одной части: кадр size, частота FPS, без склейки."""
    w, h = size
    run("-i", clip, "-vf", f"scale={w}:{h}:force_original_aspect_ratio=increase,crop={w}:{h},setsar=1,fps={config.FPS}",
        "-map", "0:v:0", "-map", "0:a:0", "-t", f"{seconds:.3f}", "-c:v", "libx264", "-crf", "18", "-preset", "veryfast",
        "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "192k", "-movflags", "+faststart", out)
    return out


def concat(part1: Path, part2: Path, out: Path, *, part2_continues: bool) -> Path:
    """Склейка в итоговый ролик OUT_W×OUT_H ровно TOTAL_SECONDS.
    part2_continues=True — часть 2 начата с последнего кадра части 1: убираем повтор кадра."""
    w, h, fps = config.OUT_W, config.OUT_H, config.FPS
    s = f"scale={w}:{h}:force_original_aspect_ratio=increase,crop={w}:{h},setsar=1,fps={fps}"
    if part2_continues:
        v1 = f"[1:v]trim=start_frame=1,setpts=PTS-STARTPTS,{s}[v1]"
        a1 = f"[1:a]atrim=start={1 / fps:.4f},asetpts=PTS-STARTPTS[a1]"
    else:
        v1, a1 = f"[1:v]{s}[v1]", "[1:a]anull[a1]"
    graph = f"[0:v]{s}[v0];{v1};{a1};[v0][0:a][v1][a1]concat=n=2:v=1:a=1[v][a]"
    run("-i", part1, "-i", part2, "-filter_complex", graph, "-map", "[v]", "-map", "[a]",
        "-t", f"{config.TOTAL_SECONDS:.3f}", "-c:v", "libx264", "-crf", "18", "-preset", "veryfast",
        "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "192k", "-movflags", "+faststart", out)
    return out
