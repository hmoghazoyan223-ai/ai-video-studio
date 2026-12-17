"""Поддельный ComfyUI для проверки воркера без видеокарты.
Генерирует тестовый клип нужной длины (картинка + тон) вместо настоящей H3.
FAIL_FIRST=N — первые N генераций выдают брак (клип на 2 с короче), чтобы проверить переделку."""
import json
import os
import re
import subprocess
import tempfile
import threading
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

OUT = Path(tempfile.mkdtemp(prefix="fakecomfy_"))
STATE = {"history": {}, "uploads": [], "sent": {}, "runs": [], "ref2v": [], "free": 0, "fail_first": int(os.environ.get("FAIL_FIRST", "0"))}


def make_clip(path: Path, seconds: float, w: int, h: int):
    subprocess.run(["ffmpeg", "-hide_banner", "-y", "-f", "lavfi", "-i", f"testsrc2=size={w}x{h}:rate=24",
                    "-f", "lavfi", "-i", "sine=frequency=330:sample_rate=32000", "-t", f"{seconds:.4f}",
                    "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p", "-c:a", "aac",
                    "-ac", "2", str(path)], check=True, capture_output=True)


def generate_ref2v(pid: str, wf: dict):
    h3 = next(n["inputs"] for n in wf.values() if n["class_type"] == "MiniMaxH3ReferenceToVideo")
    seed = next(n["inputs"]["noise_seed"] for n in wf.values() if n["class_type"] == "RandomNoise")
    save = next(k for k, n in wf.items() if n["class_type"] == "SaveVideo")
    name = f"ref2v_{len(STATE['ref2v']):04d}.mp4"
    (OUT / "video").mkdir(exist_ok=True)
    make_clip(OUT / "video" / name, h3["length"] / 24, h3["width"], h3["height"])
    STATE["ref2v"].append({"wf": wf, "prompt": h3["prompt"], "seed": seed})
    # как настоящий ComfyUI: LoadVideo первым кладёт в outputs превью исходного ролика
    STATE["history"][pid] = {"status": {"completed": True, "status_str": "success"},
                             "outputs": {"20": {"images": [{"filename": "source.mp4", "subfolder": "", "type": "input"}]},
                                         save: {"images": [{"filename": name, "subfolder": "video", "type": "output"}]}}}


def generate(pid: str, wf: dict):
    if any(n["class_type"] == "MiniMaxH3ReferenceToVideo" for n in wf.values()):
        return generate_ref2v(pid, wf)
    inputs = {k: v for node in wf.values() if node["class_type"] != "Note" for k, v in node.get("inputs", {}).items()}
    frames = inputs.get("length")
    if not frames:  # как Math Expression настоящего шаблона: секунды → кадры вверх до сетки 17k+5
        n = max(5, round(float(inputs.get("duration", 5)) * 24))
        frames = n + (5 - n % 17) % 17
    seconds = frames / 24
    if STATE["fail_first"] > 0:
        STATE["fail_first"] -= 1
        seconds -= 2  # брак
    name = f"MiniMax_H3_{len(STATE['runs']):04d}.mp4"
    (OUT / "video").mkdir(exist_ok=True)
    make_clip(OUT / "video" / name, seconds, inputs.get("width", 768), inputs.get("height", 1376))
    STATE["runs"].append({"prompt": inputs.get("text", "") or inputs.get("prompt", ""), "unet": inputs.get("unet_name"), "seconds": seconds, "seed": inputs.get("noise_seed"),
                          "image": inputs.get("image"), "size": (inputs.get("width"), inputs.get("height"))})
    STATE["history"][pid] = {"status": {"completed": True, "status_str": "success"},
                             "outputs": {"20": {"images": [{"filename": name, "subfolder": "video", "type": "output"}],
                                                "animated": [True]}}}


class H(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def _json(self, data, code=200):
        body = json.dumps(data).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        u = urlparse(self.path)
        if u.path == "/system_stats":
            return self._json({"system": {"comfyui_version": "fake"}})
        m = re.fullmatch(r"/history/(.+)", u.path)
        if m:
            pid = m.group(1)
            return self._json({pid: STATE["history"][pid]} if pid in STATE["history"] else {})
        if u.path == "/view":
            q = parse_qs(u.query)
            p = OUT / q.get("subfolder", [""])[0] / q["filename"][0]
            data = p.read_bytes()
            self.send_response(200)
            self.send_header("Content-Type", "video/mp4")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)
            return
        self._json({"error": "nf"}, 404)

    def do_POST(self):
        n = int(self.headers.get("Content-Length", 0))
        body = self.rfile.read(n)
        if self.path == "/upload/image":
            name = f"up_{len(STATE['uploads'])}.png"
            STATE["uploads"].append(name)
            sent = re.search(rb'filename="([^"]*)"', body)
            STATE["sent"][name] = (sent.group(1).decode() if sent else "", body)
            return self._json({"name": name, "subfolder": "", "type": "input"})
        if self.path == "/prompt":
            wf = json.loads(body)["prompt"]
            pid = uuid.uuid4().hex
            generate(pid, wf)
            return self._json({"prompt_id": pid, "number": 1})
        if self.path == "/free":
            STATE["free"] += 1
            return self._json({})
        if self.path == "/interrupt":
            return self._json({})
        self._json({"error": "nf"}, 404)


def start(port: int):
    srv = ThreadingHTTPServer(("127.0.0.1", port), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv
