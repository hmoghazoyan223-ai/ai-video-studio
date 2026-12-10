"""ComfyUI: запуск процесса и клиент HTTP API."""
import json
import logging
import subprocess
import sys
import time
import uuid
from datetime import datetime
from pathlib import Path

import requests

from . import config

log = logging.getLogger("comfy")
VIDEO_EXT = (".mp4", ".webm", ".mov", ".mkv")


class ComfyError(RuntimeError):
    pass


class ComfyProcess:
    """Держит ComfyUI запущенным; restart() — если он завис или упал."""

    def __init__(self):
        self.proc = None

    def start(self):
        if not config.COMFY_MANAGED:
            return
        config.LOG_DIR.mkdir(parents=True, exist_ok=True)
        pod = f"{config.POD_ID}_" if config.POD_ID else ""   # том общий: у каждого пода свой файл лога
        logfile = open(config.LOG_DIR / f"comfy_{pod}{datetime.now():%Y%m%d_%H%M%S}.log", "ab")
        listen = "0.0.0.0" if config.COMFY_PUBLIC else "127.0.0.1"
        cmd = [sys.executable, "main.py", "--listen", listen, "--port", str(config.COMFY_PORT)]
        if config.COMFY_PUBLIC:
            cmd += ["--enable-cors-header", "*"]
        try:
            import sageattention  # noqa: F401
            cmd.append("--use-sage-attention")
        except ImportError:
            pass
        log.info("запуск ComfyUI: %s", " ".join(cmd))
        self.proc = subprocess.Popen(cmd, cwd=config.COMFY_DIR, stdout=logfile, stderr=subprocess.STDOUT)

    def alive(self):
        return self.proc is None or self.proc.poll() is None

    def restart(self):
        if not config.COMFY_MANAGED:
            return
        log.warning("перезапуск ComfyUI")
        if self.proc and self.proc.poll() is None:
            self.proc.terminate()
            try:
                self.proc.wait(30)
            except subprocess.TimeoutExpired:
                self.proc.kill()
        self.start()


class ComfyClient:
    def __init__(self, url=None):
        self.url = (url or config.COMFY_URL).rstrip("/")

    def ready(self):
        try:
            return requests.get(f"{self.url}/system_stats", timeout=5).ok
        except requests.RequestException:
            return False

    def wait_ready(self, timeout_s=900):
        t0 = time.time()
        while time.time() - t0 < timeout_s:
            if self.ready():
                return True
            time.sleep(3)
        raise ComfyError(f"ComfyUI не ответил за {timeout_s} с")

    def upload_image(self, path: Path) -> str:
        with open(path, "rb") as f:
            r = requests.post(f"{self.url}/upload/image", files={"image": (path.name, f, "image/png")},
                              data={"overwrite": "true"}, timeout=60)
        r.raise_for_status()
        return r.json()["name"]

    def upload_video(self, path: Path, name: str) -> str:
        """Кладёт ролик в input ComfyUI (адрес «upload/image» принимает любые файлы)."""
        with open(path, "rb") as f:
            r = requests.post(f"{self.url}/upload/image", files={"image": (name, f, "video/mp4")},
                              data={"overwrite": "true"}, timeout=120)
        if not r.ok:
            raise ComfyError(f"ComfyUI не принял исходный ролик: {r.status_code}")
        return r.json()["name"]

    def free(self):
        """Просит ComfyUI выгрузить модели из видеопамяти (перед сменой вида задания)."""
        try:
            requests.post(f"{self.url}/free", json={"unload_models": True, "free_memory": True}, timeout=30)
        except requests.RequestException as e:
            log.warning("модели не выгружены: %s", e)

    def run(self, workflow: dict, out_path: Path, timeout_s: int, output_node: str = None) -> Path:
        """Ставит workflow в очередь, ждёт результата и скачивает видео в out_path."""
        r = requests.post(f"{self.url}/prompt", json={"prompt": workflow, "client_id": str(uuid.uuid4())}, timeout=60)
        resp = r.json() if r.headers.get("content-type", "").startswith("application/json") else {}
        if "prompt_id" not in resp:
            raise ComfyError(f"ComfyUI не принял workflow: {json.dumps(resp, ensure_ascii=False)[:1500] or r.text[:1500]}")
        pid, t0 = resp["prompt_id"], time.time()
        while True:
            try:
                hist = requests.get(f"{self.url}/history/{pid}", timeout=30).json()
            except requests.RequestException as e:
                hist = {}
                log.warning("history недоступна: %s", e)
            item = hist.get(pid)
            if item:
                status = item.get("status", {})
                if status.get("status_str") == "error":
                    raise ComfyError(f"ошибка генерации: {self._error_text(status)}")
                if status.get("completed"):
                    break
            if time.time() - t0 > timeout_s:
                self.interrupt()
                raise ComfyError(f"генерация дольше {timeout_s // 60} мин")
            time.sleep(3)
        log.info("сгенерировано за %.0f с", time.time() - t0)
        outputs = item.get("outputs", {})
        if output_node:  # LoadVideo тоже кладёт превью ИСХОДНОГО ролика в outputs — берём только узел результата
            outputs = {output_node: outputs.get(output_node, {})}
        video = self._find_video(outputs)
        if not video:
            raise ComfyError("в результате нет видеофайла")
        params = {"filename": video["filename"], "subfolder": video.get("subfolder", ""), "type": video.get("type", "output")}
        with requests.get(f"{self.url}/view", params=params, stream=True, timeout=300) as resp_v:
            resp_v.raise_for_status()
            out_path.parent.mkdir(parents=True, exist_ok=True)
            with open(out_path, "wb") as f:
                for chunk in resp_v.iter_content(1 << 20):
                    f.write(chunk)
        return out_path

    def clear_history(self):
        """Просит ComfyUI забыть историю выполненных заданий (иначе она копится в памяти)."""
        try:
            requests.post(f"{self.url}/history", json={"clear": True}, timeout=10)
        except requests.RequestException:
            pass

    def interrupt(self):
        try:
            requests.post(f"{self.url}/interrupt", timeout=10)
        except requests.RequestException:
            pass

    @staticmethod
    def _error_text(status: dict) -> str:
        """Из сообщений ComfyUI — только суть: какой узел и какое исключение."""
        for msg in status.get("messages", []):
            if isinstance(msg, list) and len(msg) == 2 and msg[0] == "execution_error":
                d = msg[1]
                return f"узел {d.get('node_type')} ({d.get('node_id')}): {d.get('exception_type')}: {str(d.get('exception_message', '')).strip()[:800]}"
        return json.dumps(status.get("messages", status), ensure_ascii=False)[:1500]

    @staticmethod
    def _find_video(outputs: dict):
        for node_out in outputs.values():
            for items in node_out.values():
                if isinstance(items, list):
                    for it in items:
                        if isinstance(it, dict) and str(it.get("filename", "")).lower().endswith(VIDEO_EXT):
                            return it
        return None
