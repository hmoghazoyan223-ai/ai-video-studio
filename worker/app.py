"""API воркера (порт 8000).

GET  /health               готов ли воркер (без токена)
POST /jobs                 принять задание → 202 {"job_id"}; тот же story_id → то же задание
GET  /jobs/<job_id>        статус и результат
PUT  /workflows/<name>     загрузить воркфлоу ComfyUI (формат API): fasth3 (h3_i2v — только из образа)
Все запросы, кроме /health, — с заголовком  Authorization: Bearer <STUDIO_TOKEN>.
"""
import hmac
import json
import logging
import queue
import re
import threading
import time
import traceback
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import requests

from . import config, pipeline, ref2v, workflows
from .comfy import ComfyClient, ComfyProcess

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(levelname)s %(message)s")
log = logging.getLogger("worker")


class JobManager:
    def __init__(self, comfy: ComfyClient, comfy_proc: ComfyProcess):
        self.comfy, self.comfy_proc = comfy, comfy_proc
        self.jobs, self.by_story = {}, {}
        self.q = queue.Queue()
        self.lock = threading.Lock()
        self.running = None
        self.last_activity = time.time()
        config.JOBS_DIR.mkdir(parents=True, exist_ok=True)
        self._restore()

    # --- хранение заданий на томе: переживают перезапуск воркера ---
    def _path(self, job_id) -> Path:
        return config.JOBS_DIR / f"{job_id}.json"

    def _save(self, job):
        config.JOBS_DIR.mkdir(parents=True, exist_ok=True)   # том общий: папка должна быть на месте при любой записи
        tmp = self._path(job["job_id"]).with_suffix(".tmp")
        tmp.write_text(json.dumps(job, ensure_ascii=False))
        tmp.replace(self._path(job["job_id"]))

    def _restore(self):
        root = config.STUDIO_DIR / "jobs"            # папки заданий удалённых подов: старше 7 дней — убрать
        for other in (root.iterdir() if root.is_dir() else []):
            if other.is_dir() and other != config.JOBS_DIR:   # задания чужих подов не читаем, только чистим старое
                try:
                    for f in other.glob("*.json"):
                        if time.time() - f.stat().st_mtime > 7 * 86400:
                            f.unlink(missing_ok=True)
                    # пустую папку убираем, только если её давно никто не трогал: свежая может быть у работающего пода
                    if not any(other.iterdir()) and time.time() - other.stat().st_mtime > 7 * 86400:
                        other.rmdir()
                except OSError:
                    pass
        for old in config.JOBS_DIR.glob("*.json"):  # файлы заданий старше 7 дней не нужны
            if time.time() - old.stat().st_mtime > 7 * 86400:
                old.unlink(missing_ok=True)
        for p in sorted(config.JOBS_DIR.glob("*.json"), key=lambda x: x.stat().st_mtime):
            try:
                job = json.loads(p.read_text())
            except Exception:
                continue
            self.jobs[job["job_id"]] = job
            self.by_story[job["story_id"]] = job["job_id"]
            if job["status"] in ("queued", "running"):  # воркер упал посреди работы — делаем заново
                job.update(status="queued", stage="queued")
                self._save(job)
                self.q.put(job["job_id"])

    # --- API ---
    def submit(self, data: dict):
        if isinstance(data, dict) and data.get("job_key") and "part1" not in data:
            sid = data.get("story_id")
            old = self.by_story.get(sid) if sid else None
            if old and self.jobs[old]["status"] != "failed":
                return self.jobs[old], False  # повтор: не читаем хранилище заново
            data = pipeline.load_from_storage(sid, data["job_key"])
        # ref2v узнаётся по kind или по имени <n>.job.json; всё остальное — обычное задание, как раньше
        if isinstance(data, dict) and (data.get("kind") == ref2v.KIND or str(data.get("job_key", "")).endswith(".job.json")):
            job = ref2v.validate(data)
            missing = ref2v.missing_models(ref2v.settings(job)["preset"])
            if missing:  # нет модели — отказ сразу (400 с причиной), в очередь не ставим
                log.error(ref2v.missing_message(missing))
                raise pipeline.JobError(ref2v.missing_message(missing), kind="infra")
        else:
            job = pipeline.validate(data)
            if job.get("workflow") in ("h3_i2v", "h3_t2v"):  # нет модели — отказ сразу (400 с причиной), в очередь не ставим
                try:
                    missing = workflows.missing_models(job["workflow"])
                except workflows.WorkflowError as e:
                    raise pipeline.JobError(f"воркфлоу {job['workflow']} недоступен на этом поде: {e}", kind="infra")
                if missing:
                    msg = f"нет файлов моделей для {job['workflow']}: " + ", ".join(missing)
                    log.error(msg)
                    raise pipeline.JobError(msg, kind="infra")
        with self.lock:
            old = self.by_story.get(job["story_id"])
            if old and self.jobs[old]["status"] != "failed":
                return self.jobs[old], False
            job_id = "j_" + uuid.uuid4().hex[:12]
            job.update(job_id=job_id, status="queued", stage="queued", attempt=0, part=None,
                       result=None, error=None, created=time.time(), started=None, finished=None)
            self.jobs[job_id] = job
            self.by_story[job["story_id"]] = job_id
            self._save(job)
            self.q.put(job_id)
            self.last_activity = time.time()
            return job, True

    def public(self, job: dict) -> dict:
        keys = ("job_id", "story_id", "status", "stage", "part", "attempt", "result", "error", "created", "started", "finished")
        out = {k: job.get(k) for k in keys}
        out["queue_position"] = self._position(job["job_id"]) if job["status"] == "queued" else 0
        return out

    def _position(self, job_id):
        with self.q.mutex:
            items = list(self.q.queue)
        return items.index(job_id) + 1 if job_id in items else 0

    # --- обработка по одному (одна видеокарта) ---
    def loop(self):
        while True:
            job_id = self.q.get()
            job = self.jobs.get(job_id)
            if not job or job["status"] not in ("queued",):
                continue
            self.running = job_id
            job.update(status="running", started=time.time())
            self._save(job)

            def report(**kw):
                job.update(kw)
                self._save(job)
                log.info("%s %s", job_id, kw)

            try:
                if not self.comfy_proc.alive():
                    self.comfy_proc.restart()
                self.comfy.wait_ready()
                handler = ref2v if job.get("kind") == ref2v.KIND else pipeline
                job["result"] = handler.process(job, report, self.comfy, self.comfy_proc)
                job.update(status="done", stage="done", error=None)
            except Exception as e:
                log.error("%s ошибка: %s\n%s", job_id, e, traceback.format_exc())
                job.update(status="failed", stage="failed", error={"message": str(e)[:2000], "type": type(e).__name__,
                                  "kind": getattr(e, "kind", None) or "infra"})
            job["finished"] = time.time()
            self._save(job)
            if job.get("kind") == ref2v.KIND:
                ref2v.write_result(job, self.public(job))
            else:
                pipeline.write_result(job)
            if config.CLEAN_AFTER_JOB:
                try:
                    freed = pipeline.cleanup_after_job(self.comfy)
                    log.info("%s уборка: освобождено %.1f МБ", job_id, freed / 1e6)
                except Exception as e:
                    log.warning("уборка не удалась: %s", e)
            if job.get("kind") == ref2v.KIND:
                with self.q.mutex:
                    queued = self.q.queue[0] if self.q.queue else None
                ref2v.after_job(self.comfy, self.jobs.get(queued))
            self.running = None
            self.last_activity = time.time()

    def idle_watchdog(self):
        """Под без заданий дольше IDLE_MINUTES удаляет сам себя (если SELF_DELETE=1)."""
        while True:
            time.sleep(30)
            if not config.SELF_DELETE or self.running or not self.q.empty():
                continue
            if time.time() - self.last_activity < config.IDLE_MINUTES * 60:
                continue
            if not (config.RUNPOD_POD_ID and config.SELF_DELETE_KEY):
                log.error("самоудаление невозможно: нет RUNPOD_POD_ID или ключа")
                continue
            log.warning("простой %d мин — удаляю под %s", config.IDLE_MINUTES, config.RUNPOD_POD_ID)
            try:
                r = requests.delete(f"{config.RUNPOD_API}/v2/pods/{config.RUNPOD_POD_ID}",
                                    headers={"Authorization": f"Bearer {config.SELF_DELETE_KEY}"}, timeout=30)
                log.warning("ответ RunPod: %s %s", r.status_code, r.text[:300])
            except requests.RequestException as e:
                log.error("самоудаление не удалось: %s", e)
            self.last_activity = time.time()  # следующая попытка через IDLE_MINUTES


def whisper_ready():
    return (not config.CHECK_SPEECH) or Path(config.WHISPER_MODEL).exists()


def make_handler(mgr: JobManager):
    class Handler(BaseHTTPRequestHandler):
        server_version = "studio/1"

        def log_message(self, fmt, *args):
            log.info("%s %s", self.address_string(), fmt % args)

        def _send(self, code, data):
            body = json.dumps(data, ensure_ascii=False).encode()
            self.send_response(code)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def _authorized(self):
            if not config.TOKEN:
                self._send(503, {"error": "на поде не задан STUDIO_TOKEN"})
                return False
            got = self.headers.get("Authorization", "").removeprefix("Bearer ").strip()
            if not hmac.compare_digest(got, config.TOKEN):
                self._send(401, {"error": "неверный токен"})
                return False
            return True

        def _body(self):
            n = int(self.headers.get("Content-Length", 0))
            data = self.rfile.read(n)  # читаем целиком, иначе клиент увидит обрыв связи вместо ответа
            if n > 40 * 1024 * 1024:
                raise ValueError("задание больше 40 МБ: уменьшите картинки (воркеру нужен кадр 768×1376) или передайте image_url")
            return json.loads(data or b"{}")

        def do_GET(self):
            if self.path == "/health":
                comfy_ok = mgr.comfy.ready()
                wfs = workflows.available()
                story = workflows.story_workflows()
                try:
                    h3_ready = "h3_i2v" in story and not workflows.missing_models("h3_i2v")
                except workflows.WorkflowError:
                    h3_ready = False
                try:
                    t2v_ready = "h3_t2v" in story and not workflows.missing_models("h3_t2v")
                except workflows.WorkflowError:
                    t2v_ready = False
                return self._send(200, {
                    "ready": comfy_ok and "fasth3" in wfs and whisper_ready(),
                    "comfy": comfy_ok, "workflows": wfs, "whisper": whisper_ready(),
                    "story_workflows": story, "h3_i2v_ready": h3_ready, "h3_t2v_ready": t2v_ready,
                    "running": mgr.running, "queue": mgr.q.qsize(), "pod_id": config.POD_ID or None, "worker_version": config.WORKER_VERSION,
                    "comfyui_commit": Path("/opt/COMFYUI_COMMIT").read_text().strip() if Path("/opt/COMFYUI_COMMIT").exists() else None,
                })
            if self.path == "/disk":
                if not self._authorized():
                    return
                return self._send(200, pipeline.disk_report())
            m = re.fullmatch(r"/jobs/([\w-]+)", self.path)
            if m:
                if not self._authorized():
                    return
                job = mgr.jobs.get(m.group(1))
                return self._send(200, mgr.public(job)) if job else self._send(404, {"error": "нет такого задания"})
            self._send(404, {"error": "нет такого адреса"})

        def do_POST(self):
            if self.path == "/disk/clean":
                if not self._authorized():
                    return
                try:
                    names = self._body().get("targets")
                except Exception:
                    names = None
                allowed = sorted(pipeline.CLEAN_TARGETS)
                if not isinstance(names, list) or not names or any(n not in pipeline.CLEAN_TARGETS for n in names):
                    return self._send(400, {"error": f"targets: список из {allowed}"})
                if pipeline.clean_state["running"]:
                    return self._send(409, {"error": "уборка уже идёт"})
                threading.Thread(target=pipeline.clean_volume, args=(names,), daemon=True).start()
                return self._send(202, {"started": names, "check": "GET /disk -> clean"})
            if self.path != "/jobs":
                return self._send(404, {"error": "нет такого адреса"})
            if not self._authorized():
                return
            try:
                job, created = mgr.submit(self._body())
            except (pipeline.JobError, ValueError) as e:
                return self._send(400, {"error": str(e)})
            self._send(202 if created else 200, {"job_id": job["job_id"], "status": job["status"], "created": created})

        def do_PUT(self):
            m = re.fullmatch(r"/workflows/([\w-]+)", self.path)
            if not m:
                return self._send(404, {"error": "нет такого адреса"})
            if not self._authorized():
                return
            try:
                mapping = workflows.save(m.group(1), self._body())
            except (workflows.WorkflowError, ValueError) as e:
                return self._send(400, {"error": str(e)})
            self._send(200, {"saved": m.group(1), "fields": mapping})

    return Handler


def main():
    comfy_proc = ComfyProcess()
    comfy_proc.start()
    comfy = ComfyClient()
    comfy_proc.clients.append(comfy)
    mgr = JobManager(comfy, comfy_proc)
    threading.Thread(target=mgr.loop, daemon=True).start()
    threading.Thread(target=mgr.idle_watchdog, daemon=True).start()
    missing = ref2v.missing_models()
    if missing:
        log.warning(ref2v.missing_message(missing))
    started = pipeline.clean_volume_on_start()
    if started:
        log.info("уборка тома при старте: удаляю %s", started)
    log.info("воркер на порту %d; воркфлоу: %s; самоудаление: %s", config.PORT, workflows.available(), config.SELF_DELETE)
    ThreadingHTTPServer(("0.0.0.0", config.PORT), make_handler(mgr)).serve_forever()


if __name__ == "__main__":
    main()
