---
name: worker-architecture-map
description: Map of the ai-video-studio RunPod worker (ComfyUI + MiniMax H3): flow, key files, settings, known weak points. Verified 2026-12-17.
metadata:
  type: project
---

Repo C:\Users\hmogh\Desktop\ai-video-studio = RunPod worker image used by content-engine (decisions live in content-engine/docs/decisions.md; V11: stories stay on own pod with FastH3; AMENDED by V45 17 Dec 2026: stories -> full H3 workflow 'h3_i2v' baked in image, per-job job.json 'workflow'/'attempts' (default 2), h3_full + last-attempt fallback + sage auto-enable to be removed, GPU RTX PRO 6000; built in steps, only step 1 (ff-merge feature/ref-story 33f09a7 into main, local) approved. V46 ladder, V47 re-baselines, V48 ceiling suspended for stories).
- Code state below is pre-V45 (verify after each step is built).

- Image: Dockerfile; python 3.12, torch cu130 UNPINNED (resolved list only in /constraints.txt inside image + CI log), ComfyUI pinned COMFYUI_REF 9e7bef50 (3 Dec 2026, overridable via build.yml input comfyui_ref), KJNodes main UNPINNED and no shipped workflow uses a KJNodes node.
- Start: docker/entrypoint.sh symlinks /workspace/ComfyUI/models -> /opt/ComfyUI/models, exec worker.app. README: A100 80GB, container disk 50 GB.
- comfy.py: worker launches ComfyUI itself; fixed flags, no passthrough env; auto-adds --use-sage-attention if sageattention importable (not installed today). run() polls /history/{pid} every 3 s.
- app.py: one FIFO queue, one job at a time; ComfyUI restart only if dead; /health -> /system_stats, ready needs fasth3 + whisper; reports comfyui_commit.
- pipeline.py story jobs: attempts 1..MAX-1 = fasth3, LAST attempt = h3_full if present (pipeline.py:342); timeout PART_TIMEOUT_MIN=20 for both; on timeout -> ComfyUI restart (models reloaded). Whisper speech check per attempt.
- workflows.py: class/key-based auto-detect (LoadImage, prompt/text strings, length/frames, duration Float title, noise_seed, int width/height, ImageScaleToTotalPixels megapixels); override <name>.nodes.json; volume /workspace/studio/workflows wins over image (volume shared by pods!).
- ref2v.py separate area: own workflows, POST /free before/after ref2v jobs; full preset 20 steps base ref2va = 233 s/step on RTX PRO 6000 (~78 min), REF2V_FULL_TIMEOUT_MIN 85, engine limit 90.
- Weak points: unpinned torch/KJNodes; sage auto-enable trap; h3_full only usable as last retry with 20-min timeout; no ComfyUI version recorded in repo (check /system_stats).
