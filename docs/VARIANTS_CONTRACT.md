# VARIANTS_CONTRACT: the job format of «Варианты видео» (kind `ref2v`)

Status: written 10 Dec 2026 by the engine side. The studio service lives in another repository and must be built against this file; **it was not changed and no
real pod has received a `ref2v` job** (NOT VERIFIED). Transport, token, retries and status polling are the same as for story jobs.

## 1. Files in R2 (same bucket as story jobs)

| Key | Who writes | Content |
|---|---|---|
| `variants/<run>/source.mp4` | engine, once per run | the source video (H.264 + AAC, 2.0 - 15.0 s) |
| `variants/<run>/<n>.job.json` | engine, before each send | the job document (section 2) |
| `variants/<run>/<n>.mp4` | **studio** | the result of clip `n` |
| `variants/<run>/<n>.result.json` | **studio** | the last state of the job (same shape as the GET reply), written when it ends; read by the engine when the pod does not answer |

## 2. The job document `variants/<run>/<n>.job.json`

```json
{
  "kind": "ref2v",
  "story_id": "variants-12-3",
  "source_key": "variants/12/source.mp4",
  "prompt": "subject_definitions:\n<Video 1>: ...\n\nsummary:\n...",
  "seed": 1934402117,
  "length_s": 12.4,
  "result_key": "variants/12/3.mp4"
}
```

| Field | Type | Meaning |
|---|---|---|
| `kind` | string, always `ref2v` | video restyling from a source video |
| `story_id` | string `variants-<run>-<n>` | the job's identity (the pod keeps one job per `story_id`, like story jobs) |
| `source_key` | R2 key | `<Video 1>` and `<Audio 1>` of the prompt are this file and its audio track |
| `prompt` | string | the full H3 prompt, six sections (`subject_definitions`, `summary`, `retention_analysis`, `detailed_description`, `overall_soundscape`, `non_diegetic_music`); **the same for every clip of a run** |
| `seed` | integer 1 .. 2147483647 | the clip's own random seed |
| `length_s` | number, at most 15.0 | the target length (same as the source) |
| `result_key` | R2 key | where the finished clip must be written (MP4 with the original audio) |

The studio must not add subtitles, labels or any text to the picture.

## 3. Sending: POST `https://<podId>-8000.proxy.runpod.net/jobs`

Headers: `Authorization: Bearer <STUDIO_TOKEN>`, `Content-Type: application/json`.

Request body (the same two fields as story jobs; `job_key` points to the document of section 2):

```json
{"story_id": "variants-12-3", "job_key": "variants/12/3.job.json"}
```

Replies:

| Code | Body | Engine behaviour |
|---|---|---|
| 200 / 202 | `{"job_id": "<id>", "status": "queued"}` | the clip is «в очереди пода»; `job_id` is polled |
| 400 | `{"error": "<reason>"}` | the clip fails with the reason (no automatic resend) |
| 401 / 403 | any | the clip fails (token / pod id) |
| 500 / 502 / 503 / 504, network error | any | retried up to 3 times on the **same** pod; still unclear -> the clip fails and the next «Повторить» goes to that pod only |
| connection refused / connect timeout / proxy 404 with empty body | | the next pod of the run is tried |

A pod that already has a job for this `story_id` must answer with that job (200 / 202), not start a second one.

## 4. Status: GET `https://<podId>-8000.proxy.runpod.net/jobs/<job_id>`

Headers: `Authorization: Bearer <STUDIO_TOKEN>`. Reply `200` with:

```json
{"status": "queued", "queue_position": 2}
{"status": "running", "stage": "generating", "started": 1765360000.0}
{"status": "done", "started": 1765360000.0, "finished": 1765360290.5}
{"status": "failed", "started": 1765360000.0, "finished": 1765360050.0,
 "error": {"kind": "infra", "type": "OOM", "message": "out of memory"}}
```

| Field | Meaning |
|---|---|
| `status` | `queued` \| `running` (any other non-final value is treated as running) \| `done` \| `failed` |
| `started`, `finished` | Unix seconds on the pod's clock; `finished - started` is the GPU time the engine prices |
| `queue_position` | optional, while queued |
| `error` | when failed: text, or `{kind: content\|input\|infra, type, message}` |

`done` means the file at `result_key` exists and is complete.

The engine fails a clip after `STUDIO_UNREACHABLE_FAIL_MIN` (default 20) minutes without any answer (pod and `result.json`), and after `STUDIO_RUNNING_MAX_MIN`
(default 90) minutes of running.

## 5. `GET /health` (pod choice)

The same as for story jobs: `{"ready": true, "queue": 0, "running": null}`. With several pods the least loaded ready pod is chosen per clip.

## 6. Stop

There is no cancel call (as for story jobs). «Остановить» stops sending; jobs already on a pod run to the end.
