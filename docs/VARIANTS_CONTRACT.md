# VARIANTS_CONTRACT: the job format of «Варианты видео» (kind `ref2v`)

Status: written 10 Dec 2026 by the engine side. The studio service lives in another repository and must be built against this file; **it was not changed and no
real pod has received a `ref2v` job** (NOT VERIFIED). Transport, token, retries and status polling are the same as for story jobs.

## 0. Mode `remake` (the default since 11 Dec 2026): a single-part STORY job

The studio films a remake as it films a story, with part 1 only. Same transport, token, request (section 3, with `job_key` =
`studio/stories/<id>/job.json`), status and `result.json` as for story jobs. `story_id` = `variants-<run>-<n>` (a string, not a number).

| Key | Who writes | Content |
|---|---|---|
| `studio/stories/variants-<run>-<n>/start1.jpg` | engine | the start image |
| `studio/stories/variants-<run>-<n>/job.json` | engine, last | the job document below |
| `studio/stories/variants-<run>-<n>/raw.mp4` | **studio** | the result (plain MP4, no text on the picture) |
| `studio/stories/variants-<run>-<n>/result.json` | **studio** | the last state, as for stories |

```
{"story_id": "variants-12-3", "language": "Armenian",
 "part1": {"prompt": "For the target video, ...", "image": "start1.jpg", "frames": 311, "seconds": 13},
 "lines": [{"part": 1, "speaker": "A", "text": "..."}]}
```

**What the studio must accept (NOT VERIFIED: the studio service is in another repository and was not changed):** a job.json WITHOUT `part2` and
without `start2.jpg` (render part 1, write `raw.mp4`, no continuation, no join); `frames` other than 362 (17k + 5, from 56 to 362) with `seconds`
= the length rounded up; `lines` possibly empty, more than four, from more than two people (`speaker` is "A" for the first speaker and "V" for
every other one); a start image that is not 9:16 when the source is not vertical; a text `story_id`.

The sections below describe the mode `ref2v` (setting `VARIANTS_MODE=ref2v`; kept, unused by default).

## 1. Files in R2 (same bucket as story jobs)

| Key | Who writes | Content |
|---|---|---|
| `variants/<run>/source.mp4` | engine, once per run | the source video (H.264 + AAC, 2.0 - 15.0 s) |
| `variants/<run>/<n>.job.json` | engine, before each send | the job document (section 2) |
| `variants/<run>/<n>.ref<i>.jpg` | engine, before the confirmation | restyle only: the picture of person `i` in clip `n` (section 7) |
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

The engine then writes the same AI label as on story videos (an XMP metadata box, no re-encode) and keeps its labelled copy at `variants/<run>/<n>.labeled.mp4`; that
copy is what the owner watches and downloads. For this the result must be a plain MP4 (ISO base media, not a QuickTime `qt` brand) without an XMP box of its own.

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

## 7. Mode `restyle` (11 Dec 2026): the `ref2v` job with reference pictures

Everything in sections 1-6 holds. The differences: `job.json` has one more field, `ref_images`; each clip has its OWN `prompt`; the
engine sends the source video at 24 fps.

| Field | Type | Meaning |
|---|---|---|
| `ref_images` | list of 1 to 6 file names | pictures of the new people, in the folder of `source_key` (`variants/<run>/`). Their ORDER is the numbering of the prompt: the first is `<Picture 1>` (`ref_image_0` of the H3 node), the second `<Picture 2>`, and so on. |

The names are `<n>.ref<i>.jpg` (clip number, person number), because every clip of a run has other people. The pod loads them as the H3
node's reference images beside `<Video 1>` and `<Audio 1>`. A job without `ref_images` is the plain `ref2v` job.

```json
{
  "kind": "ref2v",
  "story_id": "variants-12-3",
  "source_key": "variants/12/source.mp4",
  "prompt": "subject_definitions:\n<Video 1> is the source video for the target video edit.\n<Audio 1> is the synchronized audio track of <Video 1> and is reused in the target video.\n<Subject 1> is the new person shown in <Picture 1>: a woman aged about 40 with an oval face, ...\n<Subject 2> is the new person shown in <Picture 2>: a man aged about 55 with ...\n\nsummary:\n[video editing + reference generation + audio reuse] The target video is an edited version of <Video 1>. ...\n\nretention_analysis:\n<Video 1> (source video editing): fully_preserved - ...\n<Audio 1>: fully_copy - ...\n\ndetailed_description:\n...\n\noverall_soundscape:\nReuse <Audio 1> unchanged: ...\n\nnon_diegetic_music:\nAs present in <Audio 1>, reused unchanged.",
  "ref_images": ["3.ref1.jpg", "3.ref2.jpg"],
  "seed": 1934402117,
  "length_s": 12.4,
  "result_key": "variants/12/3.mp4"
}
```

**The studio must (NOT VERIFIED: the studio service is in another repository and was not changed):** read `ref_images` from the folder of
`source_key`, pass them to H3 in that order, and keep the source's audio track connected to the reference video.

## 8. A new story from references: the `ref2v` job without `source_key` (studio worker `2026-12-13.1` or newer)

Sections 1-6 hold (transport, `job_key` = `<folder>/<n>.job.json`, status, `result.json`). A job document WITHOUT `source_key` renders a new
clip from reference pictures and voices only: no `<Video 1>`, no source audio; the clip keeps the audio the model generated. Reference files
lie in the folder of `job_key`. Older workers reject such a job with 400 (`нет source_key`). With `source_key`, a job is unchanged, and the
fields below are rejected with 400.

| Field | Type | Meaning |
|---|---|---|
| `length_s` / `frames` | number ≤ 15 / integer 17k+5, 56 .. 362 | at least one; `frames` at 24 fps; with both, `length_s` trims the result |
| `seed` | integer 1 .. 2147483647, optional | seed of the first take; random when absent; every later take gets a new random seed |
| `ref_images` | up to 6 file names (jpg, jpeg, png, webp) | `<Picture 1..N>` in list order |
| `ref_audios` | up to 3 file names (wav, mp3, m4a) | voice / audio references, `<Audio 1..N>` in list order (H3 node inputs `ref_audios.ref_audio_N`) |
| `lines` | list of `{speaker, text}`, optional | the spoken text; turns on the Whisper speech check |
| `language` | string, optional | language of `lines`, as in story jobs (default `Russian`) |
| `speech_min` | number 0 .. 1, only with `lines` | pass threshold; default the pod's `SPEECH_MATCH_MIN` (0.85) |
| `attempts` | integer 1 .. 3, default 1 | takes; the pod stops at the first take that passes |
| `preset`, `steps`, `resolution`, `cfg` | optional | as for every `ref2v` job (`full` works) |

The result is 720×1280, 24 fps. The best take is written to `result_key` (highest speech score, ties to the earlier take), even when none
passed: the job is then `done` with `result.passed = false`. `result` adds `passed`, `attempt`, `speech_match`, `speech_min` and
`attempts` (one entry per take: `attempt`, `seed`, `seconds`, `speech_match`, `heard`, `passed`, `error` when the take failed to render).
Several takes multiply the GPU time; `STUDIO_RUNNING_MAX_MIN` (90) still applies to the whole job.

```json
{
  "kind": "ref2v",
  "story_id": "variants-40-1",
  "prompt": "subject_definitions:\n<Subject 1> is the woman shown in <Picture 1>; her voice timbre is <Audio 1> (S1).\n...",
  "ref_images": ["1.ref1.jpg"],
  "ref_audios": ["1.voice1.wav"],
  "lines": [{"speaker": "A", "text": "..."}],
  "language": "Armenian",
  "frames": 311,
  "attempts": 3,
  "result_key": "variants/40/1.mp4"
}
```
