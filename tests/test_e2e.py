"""Сквозная проверка воркера без видеокарты: поддельный ComfyUI, локальное хранилище, имитация Whisper.
Запуск из корня репозитория:  python tests/test_e2e.py"""
import base64
import json
import os
import re
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

import requests

ROOT = Path(__file__).resolve().parent.parent
TMP = Path(tempfile.mkdtemp(prefix="studio_test_"))
(TMP / "whisper").mkdir()
os.environ.update({
    "STUDIO_DIR": str(TMP / "studio"), "WORK_DIR": str(TMP / "work"), "LOG_DIR": str(TMP / "logs"),
    "COMFY_MANAGED": "0", "COMFY_URL": "http://127.0.0.1:18188", "STORAGE": "local",
    "LOCAL_STORAGE_DIR": str(TMP / "out"), "STUDIO_TOKEN": "test-token", "WHISPER_MODEL": str(TMP / "whisper"),
    "STUDIO_PORT": "18000", "BUILTIN_WORKFLOWS": str(TMP / "no_builtin"), "FAIL_FIRST": "1", "SELF_DELETE": "0",
})
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))

import fake_comfy  # noqa: E402
from worker import app, checks, config, media  # noqa: E402

API = "http://127.0.0.1:18000"
AUTH = {"Authorization": "Bearer test-token"}
SPEECH = {"bad_next": 0}


def fake_transcribe(path, language):
    """Слова из реплик последнего промпта, равномерно по длине клипа (вместо настоящего Whisper)."""
    prompt = fake_comfy.STATE["runs"][-1]["prompt"]
    text = " ".join(re.findall(r"<d>\[[^\]]+\]\s*(.*?)</d>", prompt))
    words = text.split()
    if SPEECH["bad_next"] > 0:
        SPEECH["bad_next"] -= 1
        words = ["бла"] * len(words)
    dur = media.probe(Path(path))["video_duration"]
    tail = 0.1 if SPEECH.get("long_next") else 0.9  # long_next — речь до самого конца клипа
    SPEECH["long_next"] = 0
    step = (dur - 0.3 - tail) / max(len(words), 1)
    return [{"w": w, "start": round(0.3 + i * step, 3), "end": round(0.3 + (i + 1) * step - 0.05, 3)} for i, w in enumerate(words)]


checks.transcribe = fake_transcribe


def png_b64(w=1024, h=1536):
    p = TMP / f"img_{w}x{h}.png"
    subprocess.run(["ffmpeg", "-hide_banner", "-y", "-f", "lavfi", "-i", f"testsrc=size={w}x{h}", "-frames:v", "1", str(p)],
                   check=True, capture_output=True)
    return base64.b64encode(p.read_bytes()).decode()


def prompt(lines):
    body = " ".join(f"(S1) says: <d>[Russian] {t}</d>" for t in lines)
    return ("For the target video, at 0.00 seconds into the target video, <Picture 1> (from [Shot 1]) is fully referenced.\n\n"
            f"integrated_multimodal_description: [Shot 1] Live-action. {body}\n\noverall_soundscape: Room tone.\n\nnon_diegetic_music: N/A")


P1 = ["Вы что, не видите? Я тут сорок минут стою!", "Мне только спросить. Мне плохо.",
      "Всем плохо! Встаньте в очередь, как все нормальные люди!", "Вы правда меня не узнаёте?"]
P2 = ["Через месяц он сам пришёл ко мне. Продолжение в комментариях."]


def job(story_id, with_part2_image=True):
    return {
        "story_id": story_id, "language": "Russian",
        "part1": {"prompt": prompt(P1), "image_b64": png_b64(), "frames": 362, "seconds": 15},
        "part2": {"prompt": prompt(P2), "frames": 124, "seconds": 5, **({"image_b64": png_b64()} if with_part2_image else {})},
        "lines": [{"part": 1, "speaker": "A" if i % 2 == 0 else "V", "text": t} for i, t in enumerate(P1)]
                 + [{"part": 2, "speaker": "V", "text": P2[0]}],
    }


def wait_done(job_id, timeout=600):
    t0 = time.time()
    stages = []
    while time.time() - t0 < timeout:
        st = requests.get(f"{API}/jobs/{job_id}", headers=AUTH).json()
        if not stages or stages[-1] != st["stage"]:
            stages.append(st["stage"])
        if st["status"] in ("done", "failed"):
            return st, stages
        time.sleep(0.5)
    raise AssertionError("задание не завершилось")


def check(cond, msg):
    print(("  OK   " if cond else "  FAIL ") + msg)
    if not cond:
        raise SystemExit(1)


def main():
    fake_comfy.start(18188)
    threading.Thread(target=app.main, daemon=True).start()
    for _ in range(50):
        try:
            requests.get(f"{API}/health", timeout=1)
            break
        except requests.RequestException:
            time.sleep(0.1)

    print("1. health и загрузка воркфлоу")
    h = requests.get(f"{API}/health").json()
    check(h["comfy"] and not h["ready"] and h["workflows"] == [], f"без воркфлоу не готов: {h}")
    r = requests.put(f"{API}/workflows/fasth3", headers=AUTH, json={"nodes": [], "links": []})
    check(r.status_code == 400 and "API" in r.json()["error"], f"UI-формат отклонён: {r.json()}")
    r = requests.put(f"{API}/workflows/fasth3", json=json.loads((ROOT / "tests/sample_workflow_api.json").read_text()))
    check(r.status_code == 401, "без токена — 401")
    r = requests.put(f"{API}/workflows/fasth3", headers=AUTH, json=json.loads((ROOT / "tests/sample_workflow_api.json").read_text()))
    f = r.json().get("fields", {})
    check(r.status_code == 200 and f["prompt"] == ["12", "text"] and f["image"] == ["7", "image"]
          and f["duration"] == ["15", "duration"] and f["seed"] == ["15", "noise_seed"], f"поля найдены: {f}")
    check(requests.get(f"{API}/health").json()["ready"], "после загрузки воркфлоу — готов")

    print("2. проверка задания")
    bad = job("bad"); bad["part1"]["prompt"] = "просто текст"
    r = requests.post(f"{API}/jobs", headers=AUTH, json=bad)
    check(r.status_code == 400, f"промпт не в формате H3 — 400: {r.json()}")

    print("3. ролик с отдельной картинкой части 2 (брак части 1 по длине, брак речи части 2)")
    SPEECH["bad_next"] = 0
    j = job("st_test_A")
    r = requests.post(f"{API}/jobs", headers=AUTH, json=j)
    check(r.status_code == 202, "задание принято — 202")
    job_id = r.json()["job_id"]
    r2 = requests.post(f"{API}/jobs", headers=AUTH, json=j)
    check(r2.status_code == 200 and r2.json()["job_id"] == job_id, "повтор того же story_id — то же задание")
    SPEECH["bad_next"] = 0
    # брак речи — на первой проверке части 2: часть 1 проверяется дважды (брак длины + хорошая), потом часть 2
    orig = checks.transcribe
    calls = {"n": 0}

    def tr(path, lang):
        calls["n"] += 1
        if calls["n"] == 2:
            SPEECH["bad_next"] = 1
        return orig(path, lang)
    checks.transcribe = tr
    st, stages = wait_done(job_id)
    checks.transcribe = orig
    check(st["status"] == "done", f"готово: {st.get('error')}")
    res = st["result"]
    print("     этапы:", " → ".join(stages))
    check(res["part1"]["attempt"] == 2, f"часть 1 переделана после брака длины (попытка {res['part1']['attempt']})")
    check(res["part2"]["attempt"] == 2, f"часть 2 переделана после брака речи (попытка {res['part2']['attempt']})")
    check(abs(res["duration"] - 20.0) <= 0.05 and (res["width"], res["height"]) == (720, 1280),
          f"итог {res['duration']} с, {res['width']}x{res['height']}")
    out = Path(res["video_url"].removeprefix("file://"))
    info = media.probe(out)
    check(out.exists() and info["has_audio"] and abs(info["video_duration"] - 20.0) <= 0.05, f"файл в хранилище: {out.name}, {info}")
    w = res["words"]
    check(all(a["start"] <= b["start"] for a, b in zip(w, w[1:])) and w[-1]["start"] < 20, "слова по порядку и внутри 20 с")
    p2_first = next(x for x in w if x["w"] == "Через")
    check(15.0 < p2_first["start"] < 16.0, f"слова части 2 сдвинуты на длину части 1 ({p2_first['start']} с)")
    check(res["speech_match"] == 1.0, f"речь совпала полностью: {res['speech_match']}")
    runs = fake_comfy.STATE["runs"]
    check(len({r_["seed"] for r_ in runs}) == len(runs), "у каждой попытки свой seed")

    print("4. ролик без картинки части 2 (продолжение с последнего кадра)")
    j = job("st_test_B", with_part2_image=False)
    st, _ = wait_done(requests.post(f"{API}/jobs", headers=AUTH, json=j).json()["job_id"])
    check(st["status"] == "done" and abs(st["result"]["duration"] - 20.0) <= 0.05, f"готово: {st.get('error')}")

    print("4б. речь части 2 до самого конца — попала бы под обрезку на 20 с")
    calls["n"] = 0

    def tr_long(path, lang):
        calls["n"] += 1
        if calls["n"] == 2:  # первая проверка части 2
            SPEECH["long_next"] = 1
        return orig(path, lang)
    checks.transcribe = tr_long
    st, _ = wait_done(requests.post(f"{API}/jobs", headers=AUTH, json=job("st_test_C")).json()["job_id"])
    checks.transcribe = orig
    check(st["status"] == "done" and st["result"]["part2"]["attempt"] == 2, "часть 2 переделана, итог без обрезанной реплики")
    check(st["result"]["words"][-1]["end"] <= 20.0, f"последнее слово кончается до 20 с ({st['result']['words'][-1]['end']} с)")

    print("4в. задание из папки истории в хранилище (job_key)")
    folder = TMP / "out" / "studio" / "stories" / "st_folder_1"
    folder.mkdir(parents=True)
    for name in ("start1.jpg", "start2.jpg"):
        (folder / name).write_bytes(base64.b64decode(png_b64()))
    fj = job("ignored")
    for n in (1, 2):
        fj[f"part{n}"].pop("image_b64")
        fj[f"part{n}"]["image"] = f"start{n}.jpg"
    (folder / "job.json").write_text(json.dumps(fj, ensure_ascii=False), encoding="utf-8")
    r = requests.post(f"{API}/jobs", headers=AUTH, json={"story_id": "st_folder_1", "job_key": "studio/stories/st_folder_1/missing.json"})
    check(r.status_code == 400, f"нет job.json в хранилище — 400: {r.json()}")
    r = requests.post(f"{API}/jobs", headers=AUTH, json={"story_id": "st_folder_1", "job_key": "studio/stories/st_folder_1/job.json"})
    check(r.status_code == 202, f"задание из папки принято: {r.json()}")
    st, _ = wait_done(r.json()["job_id"])
    check(st["status"] == "done" and st["result"]["key"] == "studio/stories/st_folder_1/raw.mp4", f"ролик лёг в ту же папку: {st.get('error') or st['result']['key']}")
    time.sleep(0.5)
    res_file = json.loads((folder / "result.json").read_text(encoding="utf-8"))
    check((folder / "raw.mp4").exists() and res_file["status"] == "done" and res_file["result"]["duration"] == st["result"]["duration"]
          and len(res_file["result"]["words"]) > 0, "result.json в папке: статус, длительность, слова")

    print("4г. ролик из одной части (без part2 и start2.jpg), как «Варианты видео»")

    def single(n, frames, seconds, picture, texts):
        sid = f"variants-12-{n}"
        folder = TMP / "out" / "studio" / "stories" / sid
        folder.mkdir(parents=True)
        (folder / "start1.jpg").write_bytes(base64.b64decode(png_b64(*picture)))
        doc = {"story_id": sid, "language": "Armenian",
               "part1": {"prompt": prompt(texts), "image": "start1.jpg", "frames": frames, "seconds": seconds},
               "lines": [{"part": 1, "speaker": "A" if i == 0 else "V", "text": t} for i, t in enumerate(texts)]}
        (folder / "job.json").write_text(json.dumps(doc, ensure_ascii=False), encoding="utf-8")
        before = len(fake_comfy.STATE["runs"])
        r = requests.post(f"{API}/jobs", headers=AUTH, json={"story_id": sid, "job_key": f"studio/stories/{sid}/job.json"})
        check(r.status_code == 202, f"{sid} принято: {r.json()}")
        st, stages = wait_done(r.json()["job_id"])
        check(st["status"] == "done", f"готово: {st.get('error')}")
        time.sleep(0.5)
        res, runs = st["result"], fake_comfy.STATE["runs"][before:]
        info = media.probe(folder / "raw.mp4")
        check(len(runs) == 1 and "part2" not in res and "part2" not in stages, f"одна генерация, без части 2: {stages}")
        check(res["key"] == f"studio/stories/{sid}/raw.mp4" and json.loads((folder / "result.json").read_text(encoding="utf-8"))["status"] == "done",
              "raw.mp4 и result.json в папке истории")
        check(abs(info["video_duration"] - frames / 24) <= 0.05 and info["has_audio"], f"{info['video_duration']} с = {frames} кадров")
        return res, runs[0]

    res, run = single(1, 311, 13, (1024, 1536), P1 + ["Пятая реплика.", "Шестая реплика."])
    check((res["width"], res["height"]) == (720, 1280) and run["size"] == (768, 1376), f"вертикальная картинка — 9:16: {run['size']}")
    check(res["speech_match"] == 1.0 and res["words"], "шесть реплик проверены по речи")
    res, run = single(2, 56, 3, (1280, 720), [])
    check((res["width"], res["height"]) == (1280, 720) and run["size"] == (1376, 768), f"горизонтальная — пропорции сохранены: {run['size']}")
    check(res["speech_match"] == 1.0, "без реплик")

    base = {"story_id": "variants-12-9", "part1": {"prompt": prompt(P1), "image_b64": png_b64(), "frames": 300, "seconds": 13}, "lines": []}
    r = requests.post(f"{API}/jobs", headers=AUTH, json=base)
    check(r.status_code == 400 and "frames" in r.json()["error"], f"длина не по сетке — 400: {r.json()['error']}")
    two = job("st_no_part2")
    del two["part2"]
    r = requests.post(f"{API}/jobs", headers=AUTH, json=two)
    check(r.status_code == 400, f"реплики части 2 без part2 — 400: {r.json()['error']}")
    two = job("st_bad_part2")
    two["part2"] = None
    check(requests.post(f"{API}/jobs", headers=AUTH, json=two).status_code == 400, "part2: null — 400, как раньше")

    print("5. задания на томе переживают перезапуск воркера")
    mgr2 = app.JobManager(None, None)
    check(job_id in mgr2.jobs and mgr2.jobs[job_id]["status"] == "done", "задание восстановлено из файла")

    print("5б. настоящий экспорт шаблона FastH3 (длительность в узле Float (duration))")
    from worker import workflows
    real = workflows.unwrap(json.loads((ROOT / "tests/real_fasth3_template_api.json").read_text(encoding="utf-8")))
    m = workflows.detect(real)
    check(m.get("duration") == ["105:111", "value"] and m.get("megapixels") == ["142", "megapixels"]
          and m.get("prompt") == ["105:104", "prompt"] and m.get("seed") == ["105:15", "noise_seed"]
          and m.get("image") == ["136", "image"], f"поля найдены: {m}")
    f = workflows.fill(real, m, prompt="P", image="x.png", frames=362, seconds=15.0, seed=7)
    check(f["105:111"]["inputs"]["value"] == 15.0 and f["142"]["inputs"]["megapixels"] == 1.06
          and f["105:104"]["inputs"]["prompt"] == "P", "длительность 15 с, мегапиксели 1.06, промпт подставлены")

    print("6. нормализация речи: ударения, ё, регистр, пунктуация")
    shipped = workflows.unwrap(json.loads((ROOT / "workflows/fasth3.json").read_text(encoding="utf-8")))
    m = workflows.detect(shipped)
    f = workflows.fill(shipped, m, prompt="P", image="x.png", frames=311, seconds=311 / 24, seed=7, size=(1376, 768))
    check(f[m["frames"][0]]["inputs"][m["frames"][1]] == 311, "fasth3 из образа получает 311 кадров")
    check(checks.speech_match("Вы правда меня не узнаёте?", [{"w": "вы"}, {"w": "пра́вда"}, {"w": "меня"}, {"w": "не"}, {"w": "узнаете"}]) == 1.0,
          "ударения и ё не мешают сравнению")
    print("\nВСЕ ПРОВЕРКИ ПРОЙДЕНЫ")


if __name__ == "__main__":
    main()
