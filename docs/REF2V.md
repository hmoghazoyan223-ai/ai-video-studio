# Задания `ref2v`: тот же ролик в другом облике

Формат задания, ключи R2, ответы `POST /jobs`, `GET /jobs/{id}`, `result.json` и `/health` —
в [VARIANTS_CONTRACT.md](VARIANTS_CONTRACT.md) (копия из content-engine). Ниже только то, чего там нет.

- `stage`: queued → generating → checking → uploading → done (`retry`, если ComfyUI упал).
- `result` в ответе: `video_url`, `url_expires`, `key`, `bucket`, `duration`, `width`, `height`, `fps`, `frames`,
  `seed`, `seconds_total`.
- `length_s` ограничивает длину сверху: если он короче источника, ролик обрезается, длиннее источника не делается.
- Промпт передаётся модели без изменений.
- Нет файла модели — `POST /jobs` отвечает `400` с именем файла и папкой.

## Как делается

1. Из ролика готовится копия для модели: 24 кадра/с, размер генерации (короткая сторона 768, кратно 32),
   длина по сетке 17k+5 (хвост — повтор последнего кадра).
2. `workflows/ref2v.json`: официальный шаблон MiniMax H3 Reference to Video. Один референс-ролик с его звуком,
   20 шагов, `res_multistep` + `simple`, без LoRA. Из шаблона Hub «Video Restyling» взята только локальная часть:
   остальное там — платные API (Gemini, Claude, GPT Image, ElevenLabs) и свои узлы.
3. Картинка модели приводится к кадру, частоте и числу кадров исходного ролика. Звук — дорожка исходного
   ролика (AAC и MP3 без перекодирования).

Модель рисует на размере около 768×1344 и 24 кадрах/с. Источник крупнее этого увеличивается из меньшего кадра,
а при частоте выше 24 кадров/с часть кадров повторяется.

## Модели на томе

| Файл | Папка в `/workspace/ComfyUI/models/` | |
| --- | --- | --- |
| `minimax_h3_ref2va_pruned_int8_convrot.safetensors` | `diffusion_models/` | **новый**, 19,53 ГБ |
| `qwen3vl_32b_minimax_h3_nvfp4_awq.safetensors` | `text_encoders/` | уже есть у FastH3 |
| `minimax_h3_video_vae_int8_convrot.safetensors` | `vae/` | уже есть у FastH3 |
| `minimax_h3_audio_vae_fp32.safetensors` | `vae/` | уже есть у FastH3 |

Источник нового файла:
<https://huggingface.co/Comfy-Org/MiniMax-H3/resolve/main/diffusion_models/minimax_h3_ref2va_pruned_int8_convrot.safetensors>
(20 970 379 616 байт, SHA-256 `9255f52b6677845ad238f20dfaafa94727053694127ab7f255c048f0f9365779`).

Скачать на поде с подключённым томом:

```bash
cd /workspace/ComfyUI/models/diffusion_models
curl -fL -C - -o minimax_h3_ref2va_pruned_int8_convrot.safetensors \
  https://huggingface.co/Comfy-Org/MiniMax-H3/resolve/main/diffusion_models/minimax_h3_ref2va_pruned_int8_convrot.safetensors
sha256sum minimax_h3_ref2va_pruned_int8_convrot.safetensors
```

Без файла `POST /jobs` для `ref2v` отвечает `400` с его именем и папкой, обычные задания работают.
Недостающее воркер также пишет в лог при старте.

## Память

Модели FastH3 (fl2va) и ref2va вместе не держатся: при смене вида задания воркер просит ComfyUI выгрузить
модели (`POST /free`). Следующее задание загружает их заново. **Время переключения не измерялось.**
Задания одного вида лучше отправлять подряд.

## Выпуск нового образа и откат

Сборка больше не перезаписывает `:latest`: образ получает только тег с хешем коммита.

Прежний образ: `ghcr.io/hmoghazoyan223-ai/ai-video-studio:46061b63460001024425a1052ac5c165061043ef`,
он же `:latest` на момент разработки:
`ghcr.io/hmoghazoyan223-ai/ai-video-studio@sha256:3a9ab615a9eecb16cfb815bd8fb9504ad657c3da44b9127e25c840014efb5755`.

1. GitHub → Actions → `build-image` → **Run workflow** → ветка `feature/ref2v`.
2. Дождаться зелёных `test` и `build`. Тег образа — полный хеш коммита (виден в конце лога сборки).
3. Скачать новый файл модели на том (см. выше).
4. Поднять **один пробный под** с `Container Image = ghcr.io/hmoghazoyan223-ai/ai-video-studio:<хеш>`.
5. Проверить `GET /health`: `ready: true`; в логе пода нет строки «ref2v недоступен».
6. Отправить обычное задание, затем из «Вариантов видео» один клип на этот под; посмотреть оба ролика.
7. Если всё хорошо — указать тот же тег в Template `studio` и слить ветку в `main`.

Откат: вернуть в поле Container Image прежний тег или digest. Файл модели на томе старому образу не мешает.

## Проверка без видеокарты

```bash
python tests/test_ref2v.py
```
