# AI Video Studio — образ для RunPod.
# Внутри: ComfyUI + PyTorch cu130 + KJNodes + воркер (API на порту 8000).
# Модели НЕ в образе: они лежат на сетевом томе и подключаются при старте (/workspace/ComfyUI/models).
FROM python:3.12-slim-bookworm

ENV PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    DEBIAN_FRONTEND=noninteractive

# build-essential: Triton собирает ядра модели на лету и без компилятора C падает
RUN apt-get update \
 && apt-get install -y --no-install-recommends git ffmpeg curl ca-certificates libgl1 libglib2.0-0 build-essential \
 && rm -rf /var/lib/apt/lists/*

# PyTorch под CUDA 13.0 (ComfyUI с H3 без него работает очень медленно).
# версии образа f0df7c4, на которых снят тест полной H3 (17 дек 2026)
ARG TORCH_INDEX=https://download.pytorch.org/whl/cu130
RUN pip install torch==2.14.1+cu130 torchvision==0.29.1+cu130 torchaudio==2.11.0+cu130 --index-url ${TORCH_INDEX} \
 && pip freeze | grep -E '^(torch|torchvision|torchaudio)==' > /constraints.txt \
 && cat /constraints.txt

# ComfyUI закреплён на коммите, проверенном 3 декабря 2026 (поменять — только осознанно).
ARG COMFYUI_REF=9e7bef501473f86a55fa6a2a6b8eb651e0f1ceac
RUN git clone --filter=blob:none https://github.com/comfyanonymous/ComfyUI /opt/ComfyUI \
 && cd /opt/ComfyUI && git checkout ${COMFYUI_REF} && git rev-parse HEAD > /opt/COMFYUI_COMMIT \
 && pip install -c /constraints.txt -r requirements.txt

ARG KJNODES_REF=01cec8f4519e35fdbd4f3e40c8e72bcf3fe692db
RUN git clone --filter=blob:none https://github.com/kijai/ComfyUI-KJNodes /opt/ComfyUI/custom_nodes/ComfyUI-KJNodes \
 && cd /opt/ComfyUI/custom_nodes/ComfyUI-KJNodes && git checkout ${KJNODES_REF} \
 && pip install -c /constraints.txt -r requirements.txt

COPY worker/requirements.txt /app/worker/requirements.txt
RUN pip install -c /constraints.txt -r /app/worker/requirements.txt

COPY worker /app/worker
COPY workflows /app/workflows
COPY docker/entrypoint.sh /app/entrypoint.sh

WORKDIR /app
EXPOSE 8000 8188
CMD ["bash", "/app/entrypoint.sh"]
