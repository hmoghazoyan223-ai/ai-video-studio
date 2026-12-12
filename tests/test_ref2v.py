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
from worker import app, config, media, pipeline, ref2v  # noqa: E402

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


def idle():
    """Ждёт, пока воркер закончит и уборку после задания (статус done ставится раньше)."""
    for _ in range(300):
        h = requests.get(f"{API}/health").json()
        if h["running"] is None and h["queue"] == 0:
            return
        time.sleep(0.1)
    raise AssertionError("воркер не освободился")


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

    print("6. сетка кадров; задание ref2v само убирает свои модели")
    check(ref2v.model_frames(15.0) == 362 and ref2v.model_frames(5.0) == 124, "сетка 17k+5")
    check(ref2v.canvas(720, 1280) == (768, 1344) and ref2v.canvas(1920, 1080) == (1344, 768), "размер генерации")
    idle()
    free = fake_comfy.STATE["free"]
    check(free >= 2, f"после ref2v модели выгружены ({free})")
    wait_done(send({**story, "kind": "x"}).json()["job_id"])  # обычное задание: упадёт на пустой картинке
    idle()
    check(fake_comfy.STATE["free"] == free, "обычное задание ничего не выгружает, лишнее поле kind его не меняет")
    first, second = (send(put(n, job(n, length_s=2.0))).json()["job_id"] for n in (20, 21))
    check(wait_done(first)["status"] == "done" and wait_done(second)["status"] == "done", "два клипа в очереди готовы")
    idle()
    check(fake_comfy.STATE["free"] == free + 2, "между клипами в очереди модели остаются: выгрузка до первого и после второго")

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
    (config.COMFY_DIR / "models" / "diffusion_models" / ref2v.PRESETS["fast"]["model"]).unlink()
    r = send(put(9, job(9)))
    check(r.status_code == 400 and "fasth3_omniref" in r.json()["error"], "нет файла fast — отказ, на full не переключается")
    r = send(put(10, job(10, preset="full", length_s=2.0)))
    check(r.status_code == 202 and wait_done(r.json()["job_id"])["status"] == "done", "full при этом работает")

    print("8. картинки новых людей (ref_images)")
    (config.COMFY_DIR / "models" / "diffusion_models" / ref2v.PRESETS["fast"]["model"]).write_bytes(b"x")
    names = ["3.ref2.jpg", "3.ref1.jpg", "12.ref10.png"]  # порядок задаёт список, а не имена
    make_source("variants/12/source24.mp4", 2, rate="24")  # движок присылает 24 кадра/с
    contract = ("subject_definitions:\n<Video 1> is the source video for the target video edit.\n<Audio 1> is the "
                "synchronized audio track of <Video 1> and is reused in the target video.\n<Subject 1> is the new person "
                "shown in <Picture 1>: ...\n<Subject 2> is the new person shown in <Picture 2>: ...")
    for i, name in enumerate(names):
        subprocess.run(["ffmpeg", "-hide_banner", "-y", "-f", "lavfi", "-i", f"color=c={['red', 'green', 'blue'][i]}:size=320x480",
                        "-frames:v", "1", str(STORE / "variants" / "12" / name)], check=True, capture_output=True)
    for bad in ("ref1.jpg", [f"{i}.jpg" for i in range(7)], ["../ref1.jpg"], ["a/ref1.jpg"], ["ref1.gif"], [1]):
        r = send(put(11, job(11, ref_images=bad)))
        check(r.status_code == 400 and "ref_images" in r.json()["error"], f"400: {r.json()['error'][:90]}")
    n = len(fake_comfy.STATE["uploads"])
    temp = [config.COMFY_DIR / "input" / f"up_{n + i}.png" for i in range(4)]  # имена, которые вернёт поддельный ComfyUI
    for f in temp:
        f.write_bytes(b"x")
    st = wait_done(send(put(12, job(12, ref_images=names, length_s=2.0, prompt=contract,
                                    source_key="variants/12/source24.mp4"))).json()["job_id"])
    check(st["status"] == "done", f"готово: {st['error']}")
    check((st["result"]["fps"], st["result"]["frames"]) == (24, 48), "источник 24 к/с: те же 24 к/с и 48 кадров")
    run = fake_comfy.STATE["ref2v"][-1]
    wf, h3 = run["wf"], run["wf"]["10"]["inputs"]
    check(run["prompt"] == contract, "промпт без изменений")
    got = []
    for i, name in enumerate(names):
        node = wf[h3[f"ref_images.ref_image_{i}"][0]]
        filename, body = fake_comfy.STATE["sent"][node["inputs"]["image"]]
        got.append(node["class_type"] == "LoadImage" and filename.endswith(f"_ref{i + 1}{Path(name).suffix}")
                   and (STORE / "variants" / "12" / name).read_bytes() in body)
    check(all(got) and "ref_images.ref_image_3" not in h3, f"<Picture 1..3> — в порядке списка: {names}")
    check(h3["ref_videos.ref_video_0"] == ["21", 0] and h3["ref_video_audios.ref_video_audio_0"] == ["21", 1]
          and wf["13"]["inputs"]["steps"] == 8 and h3["ref_image_size"] == "match", "ролик и его звук на месте, preset fast")
    check(not any(f.exists() for f in temp), "загруженные в ComfyUI файлы удалены")
    st = wait_done(send(put(13, job(13, ref_images=[], length_s=2.0))).json()["job_id"])
    wf = fake_comfy.STATE["ref2v"][-1]["wf"]
    check(st["status"] == "done" and not any(k.startswith("ref_images.") for k in wf["10"]["inputs"])
          and not any(x["class_type"] == "LoadImage" for x in wf.values()), "пустой список — как без ref_images")
    runs = len(fake_comfy.STATE["ref2v"])
    st = wait_done(send(put(14, job(14, ref_images=["gone.jpg"]))).json()["job_id"])
    check(st["status"] == "failed" and st["error"]["kind"] == "input" and "gone.jpg" in st["error"]["message"]
          and len(fake_comfy.STATE["ref2v"]) == runs, f"нет файла картинки — без генерации: {st['error']['message'][:70]}")
    (STORE / "variants" / "12" / "broken.jpg").write_bytes(b"not a picture")
    st = wait_done(send(put(15, job(15, ref_images=["broken.jpg"]))).json()["job_id"])
    check(st["status"] == "failed" and st["error"]["kind"] == "input" and len(fake_comfy.STATE["ref2v"]) == runs,
          "битая картинка — без генерации")

    print("9. звук исходного ролика — на всю длину")
    long_src = make_source("variants/12/full.mp4", 15)
    info = ref2v.inspect(long_src)
    work = TMP / "audio"
    work.mkdir()
    gen = make_source("variants/12/gen.mp4", 15.1, w=544, h=960, rate="24")
    real = media.run

    def many_cores(*args):  # на поде сотни ядер: кодек держит больше кадров, чем на машине разработчика
        a = list(args)
        a[-1:-1] = ["-threads", "64"]
        return real(*a)

    media.run = many_cores
    try:
        final = ref2v.assemble(gen, long_src, work / "final.mp4", info)
        reference = ref2v.make_reference(long_src, work / "reference.mp4", info, (544, 960), 362)
    finally:
        media.run = real
    for path, name in ((final, "итог"), (reference, "копия для модели")):
        got = ref2v.inspect(path)["audio_seconds"]
        check(got >= 14.85, f"{name}: звук {got:.2f} с из 15.00")
    a, b = audio_packets(long_src), audio_packets(final)
    check(b == a[:len(b)] and len(a) - len(b) <= 1, f"все пакеты звука перенесены ({len(b)} из {len(a)})")
    short = STORE / "variants" / "12" / "short.mp4"
    subprocess.run(["ffmpeg", "-hide_banner", "-y", "-f", "lavfi", "-i", "testsrc=size=720x1280:rate=30:duration=15",
                    "-f", "lavfi", "-i", "sine=duration=12.64", "-c:v", "libx264", "-preset", "ultrafast",
                    "-pix_fmt", "yuv420p", "-c:a", "aac", str(short)], check=True, capture_output=True)
    padded = ref2v.assemble(gen, short, work / "padded.mp4", ref2v.inspect(short))
    got = ref2v.inspect(padded)["audio_seconds"]
    check(got >= 14.85, f"источник со звуком 12.64 с: дорожка дополнена тишиной до {got:.2f} с")
    try:
        ref2v.check_audio(short, info, 15.0)
        check(False, "проверка не заметила обрезанный звук")
    except pipeline.JobError as e:
        check("звук обрезан" in str(e) and e.kind == "infra", f"проверка: {e}")

    refs_story()

    print("10. восстановление после перезапуска")
    mgr = app.JobManager(None, None)
    check("variants-12-1" in mgr.by_story and "42" in mgr.by_story, "ключи повтора восстановлены")
    print("\nВСЕ ПРОВЕРКИ ref2v ПРОЙДЕНЫ")

LINES = [{"speaker": "A", "text": "Раз два три четыре пять,"}, {"speaker": "V", "text": "шесть семь восемь девять десять."}]
HEARD = "раз два три четыре пять шесть семь восемь девять десять".split()


def refs_job(n, **over):
    """Задание без source_key: новый ролик по картинкам и голосам."""
    doc = {"kind": "ref2v", "story_id": f"variants-12-{n}", "prompt": "subject_definitions:\n<Subject 1> from <Picture 1>, "
           "voice <Audio 1>.", "length_s": 2.0, "result_key": f"variants/12/{n}.mp4", **over}
    return {k: v for k, v in doc.items() if v is not None}


def refs_story():
    print("11. новый ролик без source_key: голоса, проверка речи, дубли")
    folder = STORE / "variants" / "12"
    for name, args in (("v1.wav", []), ("v2.mp3", ["-c:a", "libmp3lame"]), ("v3.m4a", ["-c:a", "aac"])):
        subprocess.run(["ffmpeg", "-hide_banner", "-y", "-f", "lavfi", "-i", "sine=frequency=220:duration=3", *args,
                        str(folder / name)], check=True, capture_output=True)
    (folder / "noaudio.wav").write_bytes((folder / "3.ref1.jpg").read_bytes())

    # Whisper подменён: каждый вызов «слышит» первые k слов из lines, k — по списку
    heard_k, languages = [], []

    def fake_transcribe(path, language):
        languages.append(language)
        k = heard_k.pop(0)
        return [{"w": w, "start": i * 0.1, "end": i * 0.1 + 0.05} for i, w in enumerate(HEARD[:k])]

    ref2v.checks.transcribe = fake_transcribe
    # что лежит в папке задания в момент загрузки итога: дубли не должны пропадать раньше
    seen = {}
    real_upload = ref2v.storage.upload

    def watch_upload(path, key):
        seen[key] = sorted(p.name for p in Path(path).parent.glob("take*.mp4") if "_" not in p.stem)
        return real_upload(path, key)

    ref2v.storage.upload = watch_upload

    for over, word in (({"length_s": None}, "length_s"), ({"length_s": None, "frames": 100}, "frames"),
                       ({"frames": 380}, "frames"), ({"attempts": 4}, "attempts"), ({"attempts": 0}, "attempts"),
                       ({"attempts": 2.0}, "attempts"), ({"lines": [{"text": ""}]}, "lines"), ({"lines": "x"}, "lines"),
                       ({"speech_min": 0.9}, "speech_min"), ({"lines": LINES, "speech_min": 1.5}, "speech_min"),
                       ({"ref_audios": ["v1.wav"] * 4}, "ref_audios"), ({"ref_audios": ["v.ogg"]}, "ref_audios"),
                       ({"ref_audios": ["a/v1.wav"]}, "ref_audios"), ({"seed": "1"}, "seed"),
                       ({"result_key": "x.mov"}, "result_key"), ({"preset": "turbo"}, "preset")):
        r = send(put(30, refs_job(30, **over)))
        check(r.status_code == 400 and word in r.json()["error"], f"400: {r.json()['error'][:90]}")
    for extra in ({"attempts": 2}, {"lines": LINES}, {"ref_audios": ["v1.wav"]}, {"frames": 124}):
        r = send(put(30, job(30, **extra)))
        check(r.status_code == 400 and "без source_key" in r.json()["error"],
              f"с source_key новые поля — 400, а не молчаливый пропуск: {r.json()['error'][:70]}")

    # a) без lines: картинка + два голоса, frames, seed не задан
    n = len(fake_comfy.STATE["uploads"])
    temp = [config.COMFY_DIR / "input" / f"up_{n + i}.png" for i in range(3)]
    for f in temp:
        f.write_bytes(b"x")
    runs = len(fake_comfy.STATE["ref2v"])
    st = wait_done(send(put(31, refs_job(31, length_s=None, frames=124, ref_images=["3.ref1.jpg"],
                                         ref_audios=["v2.mp3", "v1.wav"]))).json()["job_id"])
    check(st["status"] == "done", f"готово: {st['error']}")
    res, run = st["result"], fake_comfy.STATE["ref2v"][-1]
    wf, h3 = run["wf"], run["wf"]["10"]["inputs"]
    check(len(fake_comfy.STATE["ref2v"]) == runs + 1, "без lines — один дубль")
    check("20" not in wf and "21" not in wf and not any(k.startswith(("ref_videos.", "ref_video_audios.")) for k in h3),
          "нет <Video 1> и звука источника")
    check(wf["32"] == {"class_type": "VAEDecodeAudio", "_meta": {"title": "VAE Decode Audio"},
                       "inputs": {"samples": ["15", 0], "vae": ["4", 0]}} and wf["30"]["inputs"]["audio"] == ["32", 0],
          "звук модели: сэмплер → VAEDecodeAudio → CreateVideo")
    got = []
    for i, name in enumerate(["v2.mp3", "v1.wav"]):
        node = wf[h3[f"ref_audios.ref_audio_{i}"][0]]
        filename, body = fake_comfy.STATE["sent"][node["inputs"]["audio"]]
        got.append(node["class_type"] == "LoadAudio" and filename.endswith(f"_audio{i + 1}{Path(name).suffix}")
                   and (folder / name).read_bytes() in body)
    check(all(got) and "ref_audios.ref_audio_2" not in h3, "<Audio 1..2> — LoadAudio в порядке ref_audios")
    check(wf[h3["ref_images.ref_image_0"][0]]["class_type"] == "LoadImage", "<Picture 1> на месте")
    check((h3["width"], h3["height"], h3["length"]) == (544, 960, 124) and wf["13"]["inputs"]["steps"] == 8,
          f"fast: 544x960, 124 кадра: {h3['width']}x{h3['height']}, {h3['length']}")
    info = ref2v.inspect(STORE / res["key"])
    check((res["width"], res["height"], res["fps"], res["frames"]) == (720, 1280, 24, 124) and info["audio"]
          and info["audio_seconds"] >= 124 / 24 - 0.15, f"итог 720x1280, 24 к/с, 124 кадра, звук модели {info['audio_seconds']:.2f} с")
    check(res["passed"] is True and res["speech_match"] is None and res["attempt"] == 1 and res["speech_min"] is None
          and len(res["attempts"]) == 1 and res["attempts"][0]["seed"] == res["seed"] == run["seed"]
          and 1 <= res["seed"] <= 2147483647, f"seed без задания — случайный: {res['seed']}")
    check(not any(f.exists() for f in temp) and not languages, "файлы в ComfyUI удалены, Whisper не вызывался")
    check(result_json(31) == st, "result.json — то же, что ответ GET")

    # b) lines: первый дубль не прошёл, второй прошёл — третьего нет
    runs = len(fake_comfy.STATE["ref2v"])
    heard_k[:] = [5, 9]
    st = wait_done(send(put(32, refs_job(32, lines=LINES, attempts=3, seed=77, language="Armenian",
                                         ref_audios=["v3.m4a"]))).json()["job_id"])
    res = st["result"]
    seeds = [r["seed"] for r in fake_comfy.STATE["ref2v"][runs:]]
    check(st["status"] == "done" and len(seeds) == 2 and seeds[0] == 77 and seeds[1] != 77,
          f"стоп на первом прошедшем дубле; seed 77, потом новый: {seeds}")
    check(res["passed"] is True and res["attempt"] == 2 and res["speech_match"] == 0.9 and res["seed"] == seeds[1]
          and res["speech_min"] == config.SPEECH_MATCH_MIN, f"итог — дубль 2, порог SPEECH_MATCH_MIN {res['speech_min']}")
    a = res["attempts"]
    check([(t["attempt"], t["seed"], t["speech_match"], t["passed"]) for t in a] == [(1, 77, 0.5, False), (2, seeds[1], 0.9, True)]
          and a[0]["heard"] == " ".join(HEARD[:5]) and all(isinstance(t["seconds"], int) for t in a),
          "по каждому дублю: seed, секунды, совпадение, услышанный текст")
    check(languages[-2:] == ["Armenian", "Armenian"] and seen["variants/12/32.mp4"] == ["take1.mp4", "take2.mp4"],
          f"язык из задания; при загрузке на месте оба дубля: {seen['variants/12/32.mp4']}")

    # c) ни один не прошёл: загружается лучший (при равенстве — первый), passed false, задание done
    runs = len(fake_comfy.STATE["ref2v"])
    heard_k[:] = [6, 8, 8]
    st = wait_done(send(put(33, refs_job(33, lines=LINES, attempts=3, speech_min=0.9))).json()["job_id"])
    res = st["result"]
    seeds = [r["seed"] for r in fake_comfy.STATE["ref2v"][runs:]]
    check(st["status"] == "done" and st["error"] is None and len(seeds) == 3 and len(set(seeds)) == 3,
          f"три дубля, три разных seed: {seeds}")
    check(res["passed"] is False and res["attempt"] == 2 and res["speech_match"] == 0.8 and res["seed"] == seeds[1]
          and res["speech_min"] == 0.9 and [t["speech_match"] for t in res["attempts"]] == [0.6, 0.8, 0.8],
          "лучший дубль — 2 (0.8, раньше третьего), passed false, порог из speech_min")
    check(seen["variants/12/33.mp4"] == ["take1.mp4", "take2.mp4", "take3.mp4"] and (STORE / res["key"]).exists()
          and not (config.WORK_DIR / st["job_id"]).exists(), "все дубли целы до загрузки, после — удалены")

    # d) preset full
    heard_k[:] = [10]
    st = wait_done(send(put(34, refs_job(34, preset="full", lines=LINES))).json()["job_id"])
    wf = fake_comfy.STATE["ref2v"][-1]["wf"]
    check(st["status"] == "done" and wf["1"]["inputs"]["unet_name"] == ref2v.PRESETS["full"]["model"]
          and wf["13"]["inputs"]["steps"] == 20 and wf["12"]["inputs"]["sampler_name"] == "res_multistep"
          and (wf["10"]["inputs"]["width"], wf["10"]["inputs"]["height"], wf["10"]["inputs"]["length"]) == (768, 1344, 56)
          and wf["30"]["inputs"]["audio"] == ["32", 0] and "20" not in wf, "full: ref2va, 20 шагов, 768x1344, звук модели")
    check((st["result"]["frames"], st["result"]["passed"], st["result"]["speech_match"]) == (48, True, 1.0),
          "length_s 2.0: 56 кадров генерации, в итоге 48")

    # e) плохой голос — без генерации
    runs = len(fake_comfy.STATE["ref2v"])
    for name in ("gone.wav", "noaudio.wav"):
        st = wait_done(send(put(35, refs_job(35, ref_audios=[name]))).json()["job_id"])
        check(st["status"] == "failed" and st["error"]["kind"] == "input" and name in st["error"]["message"]
              and len(fake_comfy.STATE["ref2v"]) == runs, f"{name}: {st['error']['message'][:70]}")

    # f) задание с source_key — как раньше: один прогон, звук источника, прежний набор полей результата
    st = wait_done(send(put(36, job(36, length_s=2.0))).json()["job_id"])
    wf = fake_comfy.STATE["ref2v"][-1]["wf"]
    check(st["status"] == "done" and set(st["result"]) == {"video_url", "url_expires", "key", "bucket", "duration", "width",
          "height", "fps", "frames", "seed", "seconds_total"} and "32" not in wf and "audio" not in wf["30"]["inputs"]
          and wf["10"]["inputs"]["ref_video_audios.ref_video_audio_0"] == ["21", 1], "задание с source_key не изменилось")
    ref2v.storage.upload = real_upload


if __name__ == "__main__":
    main()
