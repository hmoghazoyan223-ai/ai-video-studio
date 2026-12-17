# AI Video Studio — контейнер для RunPod

Образ, в котором уже установлено всё, кроме моделей: ComfyUI, PyTorch cu130, KJNodes, Whisper и воркер с API.
Модели лежат на сетевом томе `s0kg3dur4q` (EUR-IS-1) и подключаются при старте.
Новый под просто скачивает образ и сразу работает, ничего не устанавливая.

```
Dockerfile                 образ
docker/entrypoint.sh       старт пода: подключает модели с тома, запускает воркер
worker/                    API воркера (порт 8000): очередь, ComfyUI, склейка, проверки, R2, самоудаление
workflows/                 воркфлоу ComfyUI по умолчанию (основные — на томе, загружаются через API)
tools/studio.py            ручная работа с подом с вашего компьютера (только стандартный Python)
examples/pharmacy/         тестовое задание (аптека) — шаблон MiniMax H3
tests/                     проверка воркера без видеокарты (поддельный ComfyUI)
.github/workflows/build.yml  тесты + сборка образа в GHCR при каждом push в main
docs/REF2V.md              задания ref2v (другой облик готового ролика): модели, выпуск и откат; контракт — VARIANTS_CONTRACT.md
```

---

## 1. GitHub: репозиторий и сборка образа (один раз, ~10 минут вашего времени)

1. Откройте https://github.com/new → имя `ai-video-studio` → **Private** → Create repository.
2. Распакуйте архив и залейте файлы:
   ```bash
   cd ai-video-studio
   git init -b main
   git add .
   git commit -m "studio container"
   git remote add origin https://github.com/<ВАШ_ЛОГИН>/ai-video-studio.git
   git push -u origin main
   ```
   Папка `.github` обязательна: в ней сборка. При загрузке через браузер её легко потерять, поэтому лучше через git.
3. Вкладка **Actions** → `build-image`. Сначала около 2 минут идут тесты, потом 30–60 минут собирается образ.
   Нужно, чтобы обе части стали зелёными. Образ: `ghcr.io/<ваш_логин>/ai-video-studio:<хеш коммита>`.
4. Пакет по умолчанию приватный, и RunPod его не скачает. Сделайте его публичным: `https://github.com/<ВАШ_ЛОГИН>?tab=packages`
   → `ai-video-studio` → **Package settings** → **Change visibility** → Public.
   Секретов в образе нет: все ключи передаются через переменные пода. Если пакет должен остаться приватным,
   добавьте в RunPod Settings → Container Registry Auth GitHub-токен с правом `read:packages`.

Каждый следующий `git push` в `main` пересобирает образ сам. Тег `:latest` сборка не перезаписывает:
на новый образ под переводят вручную (см. `docs/REF2V.md`, «Выпуск нового образа и откат»).

## 2. Cloudflare R2: ключи для загрузки роликов (один раз)

1. Cloudflare → **R2 object storage** → Overview → API Tokens → **Manage** → Create Account API token.
2. Permissions: **Object Read & Write**, ограничьте бакетом `content-engine-media` → Create.
3. Сохраните **Access Key ID** и **Secret Access Key**: секрет показывается только один раз. В чат его не присылайте.
4. Публичный домен бакету не нужен. Воркер возвращает подписанную ссылку на 7 дней (`video_url`), по ней ролик
   открывается в браузере и в плеере дашборда. Если позже подключите свой домен, задайте `R2_PUBLIC_BASE_URL`,
   и ссылки станут постоянными.
5. В RunPod → **Secrets** создайте секреты `r2_access_key_id`, `r2_secret_access_key`, `studio_token`.
   Значение `studio_token` — любая длинная случайная строка.

## 3. Первый под из образа (ручная сессия)

RunPod → Pods → Deploy:

| Поле | Значение |
| --- | --- |
| Network Volume | `s0kg3dur4q` (EUR-IS-1) |
| GPU | A100 SXM 80GB |
| Container Image | `ghcr.io/<ваш_логин>/ai-video-studio:<хеш коммита>` |
| Container Disk | 50 GB |
| Expose HTTP Ports | `8000,8188` |

Переменные окружения:

```
STUDIO_TOKEN={{ RUNPOD_SECRET_studio_token }}
R2_ACCOUNT_ID=0a94affb3128a6f2fec161ecdcbdcbb4
R2_ACCESS_KEY_ID={{ RUNPOD_SECRET_r2_access_key_id }}
R2_SECRET_ACCESS_KEY={{ RUNPOD_SECRET_r2_secret_access_key }}
R2_BUCKET=content-engine-media
COMFY_PUBLIC=1
SELF_DELETE=0
```

`COMFY_PUBLIC=1` открывает интерфейс ComfyUI только для этой ручной сессии. Движок будет создавать поды без этой переменной.
`SELF_DELETE=0`: в ручной сессии под не удаляет себя сам. Движок будет ставить `1`.

Совет: сохраните эти поля как **Template** `studio`, чтобы следующий под создавался в два клика.

Когда в логах пода появится `воркер на порту 8000`, на своём компьютере выполните:

```bash
# Windows PowerShell:  $env:STUDIO_POD="<ID пода>"; $env:STUDIO_TOKEN="<токен>"
export STUDIO_POD=<ID пода>
export STUDIO_TOKEN=<токен>
python tools/studio.py health
```
Нужно увидеть `"comfy": true` и `"whisper": true`. `"ready"` станет `true` после следующего шага.

## 4. Воркфлоу FastH3 (один раз)

1. Откройте `https://<ID пода>-8188.proxy.runpod.net` → Templates → **FastVideo FastH3: Image to Video**.
2. Если в узлах есть ширина и высота, поставьте 768 × 1376. Воркер всё равно подставит их сам.
3. Меню Workflow → **Export (API)** → файл сохранится на ваш компьютер.
4. `python tools/studio.py workflow fasth3 <файл>.json`
   В ответе будет список найденных полей: `prompt`, `image`, `duration` или `frames`, `seed`. Пришлите этот ответ в чат.
   Файл сохраняется на сетевом томе, поэтому делать это нужно только один раз.
5. Воркфлоу `h3_full` и последняя попытка полной H3 убраны: полная H3 теперь отдельный воркфлоу `h3_i2v`, он запечён в образ
   (`workflows/h3_i2v.json`) и выбирается заданием, на том его класть не нужно (с тома он не читается).

## 5. Тестовый ролик

1. Положите в `examples/pharmacy/` две картинки из GPT Image: `start1.png` и `start2.png` (что на них — в `IMAGES.txt`).
2. `python tools/studio.py send examples/pharmacy/job.json`
   Утилита показывает этапы: часть 1 → часть 2 → проверка → загрузка. В конце печатает ссылку на ролик в R2
   и время каждой части.
3. После теста: Stop Pod → Terminate.

---

## API воркера (для движка)

| Метод | Что делает |
| --- | --- |
| `GET /health` | `ready`, `comfy`, `workflows`, `story_workflows`, `h3_i2v_ready`, `whisper`, `running`, `queue` — без токена |
| `POST /jobs` | задание → `202 {"job_id"}`; повтор того же `story_id` → то же задание |
| `GET /jobs/{job_id}` | `status`: queued / running / done / failed, `stage`, `attempt`, `result`, `error` |
| `PUT /workflows/fasth3` | загрузить воркфлоу ComfyUI в формате API (`h3_i2v` и `h3_full` — 400) |

Все запросы, кроме `/health`, отправляются с `Authorization: Bearer <STUDIO_TOKEN>`.

**Задание из папки истории в R2 (основной способ для движка).** Движок кладёт в бакет папку:
```
studio/stories/<story_id>/job.json     промпты, реплики; картинки указаны именами файлов: "image": "start1.jpg"
studio/stories/<story_id>/start1.jpg
studio/stories/<story_id>/start2.jpg
```
и отправляет `POST /jobs` с телом `{"story_id": "<story_id>", "job_key": "studio/stories/<story_id>/job.json"}`.
Воркер сам читает папку и кладёт в неё же `raw.mp4` и `result.json` (статус, время слов, seed, попытки, ошибка).
Запросы через прокси RunPod должны идти со своим `User-Agent`, иначе Cloudflare отвечает 403 (код 1010).
Пример задания — `examples/pharmacy/job.json`. Движок вместо `image_path` передаёт `image_url`.

`result`: `video_url`, `key`, `duration` (20.0), `width`/`height` (720/1280), `part1`/`part2`
(модель, seed, попытка, совпадение речи, секунды), `speech_match`, `words` — время каждого слова
на шкале итогового ролика (для субтитров).

**Полная H3 по заданию (`workflow`, V45).** Необязательные поля `job.json` для ролика из одной части:
- `workflow`: `fasth3` (по умолчанию, как раньше) или `h3_i2v` (полная MiniMax H3 image-to-video, 20 шагов, кадр 768×1344,
  362 кадра, без LoRA и sage-внимания; файл `workflows/h3_i2v.json` из образа, том его не подменяет). Другое значение и `workflow`
  вместе с `part2` — 400. Если нет файлов моделей, `POST /jobs` отвечает 400 (`kind: infra`) со списком файлов.
- `attempts`: число попыток, целое от 1 до `MAX_ATTEMPTS` (по умолчанию `MAX_ATTEMPTS`). Брак переделывается новым seed тем же воркфлоу.
- Лимит на генерацию `h3_i2v` — `H3I2V_TIMEOUT_MIN` (45 мин; измерено 20,6-24,3 мин на попытку вместе с загрузкой моделей),
  у `fasth3` по-прежнему `PART_TIMEOUT_MIN`.
- При смене воркфлоу между заданиями воркер просит ComfyUI выгрузить модели (`POST /free`); после перезапуска ComfyUI — снова.
- В `result.part1` у `h3_i2v` есть `workflow: "h3_i2v"` и `source: "image"`.
- `/health`: `story_workflows` — какие воркфлоу историй есть на поде, `h3_i2v_ready` — есть ли для `h3_i2v` все файлы моделей.
  `ready` считается как раньше (FastH3 + Whisper).
- Откат: под со старым тегом образа работает как раньше, но НЕ знает поля `workflow`: его `validate()` молча игнорирует
  неизвестные поля, и ролик сделает FastH3. Поэтому движок перед отправкой должен проверить, что в `/health` есть
  `story_workflows` с `h3_i2v`. Поды «Вариантов видео» остаются на старом теге.
- SageAttention больше не включается автоматически (флага `--use-sage-attention` нет, даже если модуль установлен).

Что воркер делает сам:
- брак переделывается сразу: новый seed, тем же воркфлоу;
- речь части 2 должна закончиться до обрезки на 20,00 с;
- зависший ComfyUI перезапускается;
- задания хранятся на томе и после перезапуска пода продолжаются;
- при `SELF_DELETE=1` под удаляет себя сам после `IDLE_MINUTES` без заданий.

## Настройки (переменные окружения)

| Переменная | По умолчанию | |
| --- | --- | --- |
| `STUDIO_TOKEN` | — | обязателен |
| `R2_ACCOUNT_ID`, `R2_ACCESS_KEY_ID`, `R2_SECRET_ACCESS_KEY` | — | обязательны |
| `R2_BUCKET` | `content-engine-media` | |
| `R2_PREFIX` | `studio/raw` | папка в бакете |
| `R2_PUBLIC_BASE_URL` | — | свой домен бакета; без него `video_url` — подписанная ссылка |
| `R2_URL_TTL` | 604800 | срок подписанной ссылки, сек (максимум R2 — 7 дней) |
| `MAX_ATTEMPTS` | 3 | попыток на часть |
| `SPEECH_MATCH_MIN` | 0.85 | порог совпадения речи |
| `PART_TIMEOUT_MIN` | 20 | лимит на генерацию одной части (FastH3) |
| `H3I2V_TIMEOUT_MIN` | 45 | лимит на генерацию `workflow: h3_i2v` |
| `SELF_DELETE`, `IDLE_MINUTES` | 0, 15 | самоудаление при простое |
| `STUDIO_SELF_DELETE_KEY` | ключ пода от RunPod | свой ключ, если ключа пода не хватит для удаления |
| `COMFY_PUBLIC` | 0 | 1 — интерфейс ComfyUI на порту 8188 |

## Проверка без видеокарты

```bash
pip install requests        # и ffmpeg в системе
python tests/test_e2e.py
python tests/test_ref2v.py
```
