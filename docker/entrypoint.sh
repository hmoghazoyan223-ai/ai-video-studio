#!/usr/bin/env bash
# Старт пода: подключает модели с сетевого тома и запускает воркер.
# ComfyUI запускает и перезапускает сам воркер.
set -euo pipefail

WS=/workspace
mkdir -p "$WS/studio/workflows" "$WS/studio/jobs" "$WS/logs"

if [ -d "$WS/ComfyUI/models" ]; then
  rm -rf /opt/ComfyUI/models
  ln -s "$WS/ComfyUI/models" /opt/ComfyUI/models
  echo "модели: $WS/ComfyUI/models"
else
  echo "ВНИМАНИЕ: нет $WS/ComfyUI/models — сетевой том не подключён?"
fi

echo "ComfyUI commit: $(cat /opt/COMFYUI_COMMIT 2>/dev/null || echo unknown)"
cd /app
exec python -m worker.app
