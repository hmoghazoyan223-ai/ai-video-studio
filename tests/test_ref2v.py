"""Проверка заданий kind="ref2v" без видеокарты (поддельный ComfyUI, локальное хранилище).
Запуск из корня репозитория:  python tests/test_ref2v.py"""
import json
import os
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

import requests

ROOT = Path(__file__).resolve().parent.parent
TMP = Path(tempfile.mkdtemp(prefix="studio_ref2v_"))
os.environ.update({
    "STUDIO_DIR": str(TMP / "studio"), "WORK_DIR": str(TMP / "work"), "LOG_DIR": str(TMP / "logs"),
    "COMFY_DIR": str(TMP / "comfy"), "COMFY_MANAGED": "0", "COMFY_URL": "http://127.0.0.1:18189", "STORAGE": "local",
    "LOCAL_STORAGE_DIR": str(TMP / "out"), "STUDIO_TOKEN": "test-token", "STUDIO_PORT": "18001",
    "BUILTIN_WORKFLOWS": str(ROOT / "workflows"), "FAIL_FIRST": "0", "SELF_DELETE": "0", "CHECK_SPEECH": "0",
})
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))

import fake_comfy  # noqa: E402
from worker import app, config, pipeline, ref2v  # noqa: E402

API = "http://127.0.0.1:18001"
AUTH = {"Authorization": "Bearer test-token"}
STORE = TMP / "out"
# всё, что легко испортить «обработкой»: пробелы по краям, переносы, фигурные скобки, кириллица, ударения
PROMPT = "  <Video 1> {a|b} <Audio 1>\r\n\n«Заме́на фона» — keep 100% of the motion.\t\n "


def check(cond, msg):
    print(("  OK   " if cond else "  FAIL ") + msg)
    if not cond:
        raise SystemExit(1)


def make_source(key: str, seconds: float, w=720, h=1280, rate="30", audio=True) -> Path:
    path = STORE / key
    path.parent.mkdir(parents=True, exist_ok=True)
    args = ["ffmpeg", "-hide_banner", "-y", "-f", "lavfi", "-i", f"testsrc=size={w}x{h}:rate={rate}"]
    if audio:
        args += ["-f", "lavfi", "-i", "sine=frequency=500:sample_rate=44100"]
    args += ["-t", str(seconds), "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p"]
    args += ["-c:a", "aac"] if audio else []
    subprocess.run([*args, str(path)], check=True, capture_output=True)
    return path


def audio_packets(path: Path) -> list:
    p = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "a:0", "-show_entries", "packet=size",
                        "-of", "csv=p=0", str(path)], check=True, capture_output=True, text=True)
    return p.stdout.split()


def job(n=1, **over):
    return {"kind": "ref2v", "story_id": f"variants-12-{n}", "source_key": "variants/12/source.mp4",
            "prompt": PROMPT, "seed": 1934402117, "length_s": 6.0, "result_key": f"variants/12/{n}.mp4", **over}


def put(n, doc) -> dict:
    """Как движок: кладёт <n>.job.json в хранилище и возвращает тело POST /jobs."""
    path = STORE / "variants" / "12" / f"{n}.job.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(doc, ensure_ascii=False), encoding="utf-8")
    return {"story_id": doc.get("story_id") or f"variants-12-{n}", "job_key": f"variants/12/{n}.job.json"}


def result_json(n) -> dict:
    time.sleep(0.5)
    return json.loads((STORE / "variants" / "12" / f"{n}.result.json").read_text(encoding="utf-8"))


def send(body):
    return requests.post(f"{API}/jobs", headers=AUTH, json=body)


def wait_done(job_id, timeout=300):
    t0 = time.time()
    while time.time() - t0 < timeout:
        st = requests.get(f"{API}/jobs/{job_id}", headers=AUTH).json()
        if st["status"] in ("done", "failed"):
            return st
        time.sleep(0.2)
    raise AssertionError("задание не завершилось")


def main():
    fake_comfy.start(18189)
    threading.Thread(target=app.main, daemon=True).start()
    for _ in range(50):
        try:
            requests.get(f"{API}/health", timeout=1)
            break
        except requests.RequestException:
            time.sleep(0.1)
    source = make_source("variants/12/source.mp4", 6)

    print("1. нет модели ref2v — отказ сразу, обычные задания не затронуты")
    health = requests.get(f"{API}/health").json()
    check(health["ready"] and health["queue"] == 0 and health["running"] is None, f"health: ready, queue, running")
    r = send(put(1, job(1)))
    msg = r.json().get("error", "")
    check(r.status_code == 400 and "/workspace/ComfyUI/models/diffusion_models/fasth3_omniref_8step_pruned_int8_convrot.safetensors" in msg,
          f"400 с файлом и папкой: {msg}")
    check(not fake_comfy.STATE["ref2v"], "ComfyUI не вызывался")
    story = {"story_id": "42", "part1": {"prompt": "integrated_multimodal_description: x", "image_b64": "AA=="},
             "part2": {"prompt": "integrated_multimodal_description: y"}}
    check(pipeline.validate(json.loads(json.dumps(story))).get("kind") is None, "обычное задание проверяется как раньше")

    for folders, name in (*ref2v.models_for("fast"), *ref2v.models_for("full")):
        p = config.COMFY_DIR / "models" / folders[0] / name
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(b"x")

    print("2. разбор задания")
    for over, word in (({"prompt": "  "}, "prompt"), ({"seed": 0}, "seed"), ({"seed": 2147483648}, "seed"),
                       ({"seed": "1"}, "seed"), ({"source_key": ""}, "source_key"), ({"result_key": "../x.mp4"}, "result_key"),
                       ({"result_key": "variants/12/source.mp4"}, "source_key"), ({"length_s": 15.2}, "length_s"),
                       ({"length_s": None}, "length_s"), ({"kind": "other"}, "kind"),
                       ({"preset": "turbo"}, "preset"), ({"steps": 3}, "steps"), ({"steps": 8.0}, "steps"),
                       ({"resolution": 560}, "resolution"), ({"resolution": 1024}, "resolution"), ({"cfg": 0}, "cfg")):
        r = send(put(2, job(2, **over)))
        check(r.status_code == 400 and word in r.json()["error"], f"400: {r.json()['error']}")
    r = send(job(3))
    check(r.status_code == 400 and "job_key" in r.json()["error"], "без job_key — 400")

    print("3. ролик 720x1280, 30 к/с, 6 с")
    (config.COMFY_DIR / "input").mkdir(parents=True, exist_ok=True)
    uploaded = config.COMFY_DIR / "input" / f"up_{len(fake_comfy.STATE['uploads'])}.png"
    uploaded.write_bytes(b"x")  # имя, которое вернёт поддельный ComfyUI
    r = send(put(1, job(1)))
    check(r.status_code == 202 and r.json()["status"] == "queued" and r.json()["job_id"], f"принято: {r.json()}")
    again = send(put(1, job(1, seed=5)))
    check(again.status_code == 200 and again.json()["job_id"] == r.json()["job_id"], "тот же story_id — то же задание")
    st = wait_done(r.json()["job_id"])
    check(st["status"] == "done" and st["error"] is None and st["finished"] >= st["started"] > 0, f"готово: {st['error']}")
    res = st["result"]
    check(res["key"] == "variants/12/1.mp4" and (STORE / res["key"]).exists(), f"ролик по result_key: {res['key']}")
    check(result_json(1) == st, "variants/12/1.result.json — то же, что ответ GET")
    run = fake_comfy.STATE["ref2v"][-1]
    check(run["prompt"] == PROMPT, "промпт дошёл до воркфлоу без изменений")
    check(run["seed"] == 1934402117, "seed из задания")
    h3 = run["wf"]["10"]["inputs"]
    check((h3["width"], h3["height"], h3["length"]) == (544, 960, 158), f"кадр и длина генерации: {h3['width']}x{h3['height']}, {h3['length']}")
    wf = run["wf"]
    check(wf["1"]["inputs"]["unet_name"].startswith("fasth3_omniref") and wf["12"]["inputs"]["sampler_name"] == "euler"
          and wf["13"]["inputs"]["steps"] == 8 and wf["14"]["class_type"] == "BasicGuider"
          and wf["13"]["inputs"]["model"] == wf["14"]["inputs"]["model"] == ["42", 0], "по умолчанию — preset fast, 8 шагов")
    refs = [k for k in h3 if k.startswith("ref_")]
    check(sorted(refs) == ["ref_image_size", "ref_video_audios.ref_video_audio_0", "ref_videos.ref_video_0"],
          f"ровно один референс — исходный ролик: {refs}")
    info = ref2v.inspect(STORE / res["key"])
    src = ref2v.inspect(source)
    check((info["width"], info["height"], info["fps"], info["frames"]) == (720, 1280, src["fps"], src["frames"]),
          f"как исходный: {info['width']}x{info['height']}, {info['fps']} к/с, {info['frames']} кадров")
    a, b = audio_packets(source), audio_packets(STORE / res["key"])
    check(b == a[:len(b)] and len(a) - len(b) <= 1, f"звук исходного ролика без перекодирования ({len(b)} из {len(a)} пакетов)")
    check(not uploaded.exists() and not (config.WORK_DIR / r.json()["job_id"]).exists(), "локальные файлы удалены")

    print("4. другой кадр, без звука, 29.97 к/с; length_s задаёт длину")
    make_source("variants/12/clean.mp4", 3, w=1920, h=1080, rate="30000/1001", audio=False)
    st = wait_done(send(put(4, job(4, source_key="variants/12/clean.mp4", length_s=2.5))).json()["job_id"])
    check(st["status"] == "done", f"готово: {st['error']}")
    res = st["result"]
    check((res["width"], res["height"], res["fps"], res["frames"]) == (1920, 1080, 29.97, 75),
          f"{res['width']}x{res['height']}, {res['fps']}, {res['frames']} кадров")
    check("ref_video_audios.ref_video_audio_0" not in fake_comfy.STATE["ref2v"][-1]["wf"]["10"]["inputs"],
          "без звука — вход звука убран")

    print("5. плохой источник")
    make_source("variants/12/long.mp4", 16, w=320, h=576, audio=False)
    st = wait_done(send(put(5, job(5, source_key="variants/12/long.mp4", length_s=15.0))).json()["job_id"])
    check(st["status"] == "failed" and st["error"]["kind"] == "input" and "длиннее" in st["error"]["message"]
          and set(st["error"]) == {"kind", "type", "message"}, f"{st['error']['message']}")
    check(result_json(5) == st, "result.json неудачного задания")
    st = wait_done(send(put(6, job(6, source_key="variants/12/gone.mp4"))).json()["job_id"])
    check(st["status"] == "failed" and st["error"]["kind"] == "input", f"{st['error']['message'][:80]}")
    r = send(put(6, job(6)))
    check(r.status_code == 202 and wait_done(r.json()["job_id"])["status"] == "done", "после неудачи тот же story_id — новое задание")

    print("6. сетка кадров; модели выгружаются только при смене вида задания")
    check(ref2v.model_frames(15.0) == 362 and ref2v.model_frames(5.0) == 124, "сетка 17k+5")
    check(ref2v.canvas(720, 1280) == (768, 1344) and ref2v.canvas(1920, 1080) == (1344, 768), "размер генерации")
    check(fake_comfy.STATE["free"] == 0, "только ref2v подряд — выгрузки не было")
    wait_done(send(story).json()["job_id"])  # обычное задание: упадёт на пустой картинке, но до этого сменит вид
    check(fake_comfy.STATE["free"] == 1, "перед обычным заданием после ref2v модели выгружены")

    print("7. preset full и поля steps, resolution, cfg")
    st = wait_done(send(put(7, job(7, preset="full", length_s=2.0))).json()["job_id"])
    wf = fake_comfy.STATE["ref2v"][-1]["wf"]
    check(st["status"] == "done" and wf["1"]["inputs"]["unet_name"].startswith("minimax_h3_ref2va")
          and wf["13"]["inputs"]["steps"] == 20 and (wf["10"]["inputs"]["width"], wf["10"]["inputs"]["height"]) == (768, 1344)
          and "42" not in wf, "full — прежние настройки")
    st = wait_done(send(put(8, job(8, steps=12, resolution=480, cfg=2.5, length_s=2.0))).json()["job_id"])
    wf = fake_comfy.STATE["ref2v"][-1]["wf"]
    check(st["status"] == "done" and wf["13"]["inputs"]["steps"] == 12 and wf["10"]["inputs"]["width"] == 480
          and wf["14"]["class_type"] == "CFGGuider" and wf["14"]["inputs"]["cfg"] == 2.5
          and wf["17"]["class_type"] == "ConditioningZeroOut", f"поля задания применены: {st['error']}")
    check(fake_comfy.STATE["free"] == 3, f"смена preset тоже выгружает модели: {fake_comfy.STATE['free']}")
    (config.COMFY_DIR / "models" / "diffusion_models" / ref2v.PRESETS["fast"]["model"]).unlink()
    r = send(put(9, job(9)))
    check(r.status_code == 400 and "fasth3_omniref" in r.json()["error"], "нет файла fast — отказ, на full не переключается")
    r = send(put(10, job(10, preset="full", length_s=2.0)))
    check(r.status_code == 202 and wait_done(r.json()["job_id"])["status"] == "done", "full при этом работает")

    print("8. восстановление после перезапуска")
    mgr = app.JobManager(None, None)
    check("variants-12-1" in mgr.by_story and "42" in mgr.by_story, "ключи повтора восстановлены")
    print("\nВСЕ ПРОВЕРКИ ref2v ПРОЙДЕНЫ")

if __name__ == "__main__":
    main()
