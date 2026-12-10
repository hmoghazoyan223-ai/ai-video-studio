# Задания `ref2v`: тот же ролик в другом облике

Формат задания, ключи R2, ответы `POST /jobs`, `GET /jobs/{id}`, `result.json` и `/health` —
в [VARIANTS_CONTRACT.md](VARIANTS_CONTRACT.md) (копия из content-engine). Ниже только то, чего там нет.

- `stage`: queued → generating → checking → uploading → done (`retry`, если ComfyUI упал).
- `result` в ответе: `video_url`, `url_expires`, `key`, `bucket`, `duration`, `width`, `height`, `fps`, `frames`,
  `seed`, `seconds_total`.
- `length_s` ограничивает длину сверху: если он короче источника, ролик обрезается, длиннее источника не делается.
- Промпт передаётся модели без изменений.
- Нет файла модели — `POST /jobs` отвечает `400` с именем файла и папкой. На другой preset воркер сам не переключается.

## Настройки: необязательные поля задания

| Поле | По умолчанию | Допустимо |
| --- | --- | --- |
| `preset` | `fast` | `fast`, `full` |
| `steps` | 8 (fast), 20 (full) | 4 … 50 |
| `resolution` — короткая сторона генерации | 544 (fast), 768 (full) | 384 … 768, кратно 32 |
| `cfg` | 1.0 | 1.0 … 5.0 |

Движок эти поля не передаёт — работает `fast`. `cfg` больше 1 — два прохода на шаг (примерно вдвое дольше), на этой
модели не проверялось. Для дистиллированной модели `fast` автор указывает 8 шагов и cfg 1.0 — лучше их не менять.

- `fast`: `workflows/ref2v_fast.json`, официальный шаблон FastH3 OmniRef: 8 шагов, `euler` + `simple`, shift 12/3,
  Comfy Kitchen attention, VSA `keep_percent` 10. Кадр 9:16 — 544×960.
- `full`: `workflows/ref2v.json`, базовая ref2va: 20 шагов, `res_multistep` + `simple`, обычное (плотное) внимание,
  768×1344. На RTX PRO 6000 — 233 с на шаг, около 78 минут на 15 с.

## Как делается

1. Из ролика готовится копия для модели: 24 кадра/с, размер генерации (короткая сторона 768, кратно 32),
   длина по сетке 17k+5 (хвост — повтор последнего кадра).
2. Воркфлоу по preset (см. выше). Один референс-ролик с его звуком, без LoRA. Из шаблона Hub «Video Restyling» взята только локальная часть:
   остальное там — платные API (Gemini, Claude, GPT Image, ElevenLabs) и свои узлы.
3. Картинка модели приводится к кадру, частоте и числу кадров исходного ролика. Звук — дорожка исходного
   ролика (AAC и MP3 без перекодирования).

Модель рисует на размере preset (fast — 544×960) и 24 кадрах/с. Источник крупнее этого увеличивается из меньшего кадра,
а при частоте выше 24 кадров/с часть кадров повторяется.

## Модели на томе

| Файл | Папка в `/workspace/ComfyUI/models/` | |
| --- | --- | --- |
| `fasth3_omniref_8step_pruned_int8_convrot.safetensors` | `diffusion_models/` | **fast**, 22,2 ГБ |
| `minimax_h3_ref2va_pruned_int8_convrot.safetensors` | `diffusion_models/` | только для `full`, 19,53 ГБ |
| `qwen3vl_32b_minimax_h3_nvfp4_awq.safetensors` | `text_encoders/` | уже есть у FastH3 |
| `minimax_h3_video_vae_int8_convrot.safetensors` | `vae/` | уже есть у FastH3 |
| `minimax_h3_audio_vae_fp32.safetensors` | `vae/` | уже есть у FastH3 |

Источник файла `fast` (репозиторий FastVideo, не Comfy-Org):
<https://huggingface.co/FastVideo/FastH3-Omni-Comfy/resolve/main/diffusion_models/fasth3_omniref_8step_pruned_int8_convrot.safetensors>
(22 213 723 064 байт, SHA-256 `851b2dc9670ed864b7f1e951ac9da047d83b1c04ded9bfcc1a9e5bba0ee33f80`).

Источник файла `full`:
<https://huggingface.co/Comfy-Org/MiniMax-H3/resolve/main/diffusion_models/minimax_h3_ref2va_pruned_int8_convrot.safetensors>
(20 970 379 616 байт, SHA-256 `9255f52b6677845ad238f20dfaafa94727053694127ab7f255c048f0f9365779`).

Скачать на поде с подключённым томом:

```bash
cd /workspace/ComfyUI/models/diffusion_models
curl -fL -C - -o fasth3_omniref_8step_pruned_int8_convrot.safetensors \
  https://huggingface.co/FastVideo/FastH3-Omni-Comfy/resolve/main/diffusion_models/fasth3_omniref_8step_pruned_int8_convrot.safetensors
sha256sum fasth3_omniref_8step_pruned_int8_convrot.safetensors
```

Без файла `POST /jobs` для `ref2v` отвечает `400` с его именем и папкой, обычные задания работают.
Недостающее воркер также пишет в лог при старте.

## Память

Модели FastH3 (fl2va) и ref2va вместе не держатся: при смене вида задания воркер просит ComfyUI выгрузить
модели (`POST /free`). Следующее задание загружает их заново. **Время переключения не измерялось.**
Задания одного вида лучше отправлять подряд.

## Лицензия

[MiniMax H3 Community License](https://huggingface.co/MiniMaxAI/MiniMax-H3/blob/main/LICENSE) (под ней и веса FastH3)
не действует в ЕС, Великобритании, Южной Корее и США: там права по ней не выданы, и результаты нельзя использовать
вне разрешённой территории. Это относится и к обычным заданиям. Нужна отдельная лицензия MiniMax.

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
