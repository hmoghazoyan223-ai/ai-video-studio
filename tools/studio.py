"""Ручная работа с воркером на поде (только стандартная библиотека Python, ничего ставить не нужно).

  set STUDIO_POD=<ID пода>      (или export STUDIO_POD=... ; можно полный адрес https://...)
  set STUDIO_TOKEN=<токен>

  python tools/studio.py health
  python tools/studio.py workflow fasth3 fasth3_api.json
  python tools/studio.py send examples/pharmacy/job.json
  python tools/studio.py start <story_id> studio/stories/<story_id>/job.json   (папка истории уже в R2)
  python tools/studio.py status <job_id>

В job.json вместо image_url можно указать image_path — картинка с вашего компьютера уйдёт внутри задания.
"""
import base64
import json
import os
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path


def base_url():
    pod = os.environ.get("STUDIO_POD", "").strip()
    if not pod:
        sys.exit("задайте STUDIO_POD (ID пода)")
    return pod.rstrip("/") if pod.startswith("http") else f"https://{pod}-8000.proxy.runpod.net"


def call(method, path, data=None):
    req = urllib.request.Request(base_url() + path, method=method,
                                 data=json.dumps(data).encode() if data is not None else None,
                                 headers={"Content-Type": "application/json", "User-Agent": "ai-video-studio/1.0",
                                          "Authorization": f"Bearer {os.environ.get('STUDIO_TOKEN', '')}"})
    try:
        with urllib.request.urlopen(req, timeout=90) as r:
            return r.status, json.loads(r.read() or b"{}")
    except urllib.error.HTTPError as e:
        body = e.read()
        try:
            return e.code, json.loads(body)
        except ValueError:
            return e.code, {"error": body.decode(errors="replace")[:500]}


def load_job(path):
    job = json.loads(Path(path).read_text(encoding="utf-8"))
    for n in (1, 2):
        part = job.get(f"part{n}", {})
        if part.get("image_path"):
            p = (Path(path).parent / part.pop("image_path")).resolve()
            part["image_b64"] = base64.b64encode(p.read_bytes()).decode()
        for key in ("prompt_file",):
            if part.get(key):
                part["prompt"] = (Path(path).parent / part.pop(key)).read_text(encoding="utf-8").strip()
    return job


def main():
    if len(sys.argv) < 2:
        sys.exit(__doc__)
    cmd = sys.argv[1]
    if cmd == "health":
        print(json.dumps(call("GET", "/health")[1], ensure_ascii=False, indent=2))
    elif cmd == "workflow":
        name, file = sys.argv[2], sys.argv[3]
        code, resp = call("PUT", f"/workflows/{name}", json.loads(Path(file).read_text(encoding="utf-8")))
        print(code, json.dumps(resp, ensure_ascii=False, indent=2))
    elif cmd == "status":
        print(json.dumps(call("GET", f"/jobs/{sys.argv[2]}")[1], ensure_ascii=False, indent=2))
    elif cmd in ("send", "start"):
        # start <story_id> <job_key> — задание из папки истории в R2 (job.json + картинки уже там)
        body = {"story_id": sys.argv[2], "job_key": sys.argv[3]} if cmd == "start" else load_job(sys.argv[2])
        code, resp = call("POST", "/jobs", body)
        print(code, resp)
        if code not in (200, 202):
            sys.exit(1)
        job_id, last, t0 = resp["job_id"], None, time.time()
        while True:
            _, st = call("GET", f"/jobs/{job_id}")
            label = f"{st.get('stage')} (попытка {st.get('attempt')})" if st.get("stage") == "retry" else st.get("stage")
            if label != last:
                print(f"[{time.time() - t0:5.0f} с] {label}")
                last = label
            if st.get("status") in ("done", "failed"):
                res = dict(st.get("result") or {})
                words = res.pop("words", [])
                print(json.dumps({"status": st["status"], "error": st.get("error"), "result": res,
                                  "words_count": len(words)}, ensure_ascii=False, indent=2))
                break
            time.sleep(10)
    else:
        sys.exit(__doc__)


if __name__ == "__main__":
    main()
