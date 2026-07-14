#!/bin/bash
#SBATCH --job-name=macu-qwen-vllm
#SBATCH --partition=general
#SBATCH --gres=gpu:4
#SBATCH --cpus-per-task=16
#SBATCH --mem=192G
#SBATCH --time=2-00:00:00
#SBATCH --requeue
#SBATCH --output=slurm-macu-qwen-vllm-%j.out
#SBATCH --error=slurm-macu-qwen-vllm-%j.err
#
# Serve the Qwen bash+cua subagent model with vLLM on the `general` GPU partition
# for MACU MyPCBench runs. The QwenBashAgent talks to this via an
# OpenAI-compatible endpoint (it parses <tool_call> blocks from the raw text, so
# no server-side tool-call parser is needed) and reads screenshots, so the served
# model MUST be a Qwen vision-language model.
#
# Submit:
#   sbatch scripts/mypcbench/serve_qwen.sbatch
#   # override model / parallelism / port via env:
#   MODEL=Qwen/Qwen3.5-35B-A3B TP=4 PORT=8000 sbatch scripts/mypcbench/serve_qwen.sbatch
#
# After it starts, point the orchestrator host at it:
#   export OPENAI_BASE_URL="http://<node-hostname>:<PORT>/v1"
# (the log prints the exact URL). If the orchestrator runs on the login node and
# can't reach the compute node directly, open a tunnel:
#   ssh -N -L 8000:<node-hostname>:8000 <node-hostname>   # then use localhost:8000

set -euo pipefail

# --- The MyPCBench cua_bash baseline used qwen3.5-35b-a3b; set the exact served
#     model id here (must be the VL/multimodal checkpoint). ---
MODEL="${MODEL:-Qwen/Qwen3.5-35B-A3B}"
TP="${TP:-4}"                      # tensor-parallel size; match --gres gpu count
PORT="${PORT:-8000}"
# 65536 per MyPCBench's canonical serve (the qwen_bash agent requests up to
# 32768 output tokens, so the window must exceed prompt+output).
MAX_MODEL_LEN="${MAX_MODEL_LEN:-65536}"

# Activate the env that has vLLM. Override the conda hook via $CONDA_SETUP and the
# env name via $CONDA_ENV; both optional (skip cleanly if conda isn't used).
CONDA_SETUP="${CONDA_SETUP:-$HOME/miniconda3/etc/profile.d/conda.sh}"
[ -f "$CONDA_SETUP" ] && source "$CONDA_SETUP" && conda activate "${CONDA_ENV:-base}" 2>/dev/null || true

# HF weights cache. Point $HF_HOME at a shared cache that already holds the Qwen
# weights to avoid a ~70GB download (and note a home dir often cannot hold them).
export HF_HOME="${HF_HOME:-$HOME/.cache/huggingface}"
# Online by default: offline mode fails with an opaque LocalEntryNotFoundError if the
# cache has no snapshots/ dir for the model -- which is the case for a blob-only (xet)
# cache even when every weight file is present. Set HF_HUB_OFFLINE=1 once the cache is
# warm. If you hit LocalEntryNotFoundError, materialize the snapshot once, online:
#   HF_HOME=$HF_HOME python -c "from huggingface_hub import snapshot_download; snapshot_download('$MODEL')"
export HF_HUB_OFFLINE="${HF_HUB_OFFLINE:-0}"

NODE_HOST="$(hostname -s)"
echo "=================================================================="
echo " Serving:        $MODEL"
echo " Node:           $NODE_HOST  (GPUs: ${CUDA_VISIBLE_DEVICES:-?}, TP=$TP)"
echo " Endpoint:       http://${NODE_HOST}:${PORT}/v1"
echo " Use:            export OPENAI_BASE_URL=http://${NODE_HOST}:${PORT}/v1"
echo "=================================================================="

# A dummy key is fine for local vLLM; the agent only needs a non-empty value.
export OPENAI_API_KEY="${OPENAI_API_KEY:-local-vllm}"

# Flags mirror MyPCBench's canonical Qwen serve (README): reasoning parser for
# the model's <think> blocks, multimodal encoder settings, prefix caching.
exec vllm serve "$MODEL" \
  --host 0.0.0.0 \
  --port "$PORT" \
  --tensor-parallel-size "$TP" \
  --max-model-len "$MAX_MODEL_LEN" \
  --max-num-seqs "${MAX_NUM_SEQS:-8}" \
  --reasoning-parser qwen3 \
  --mm-encoder-tp-mode data \
  --mm-processor-cache-type shm \
  --enable-prefix-caching \
  --trust-remote-code \
  --served-model-name "$MODEL"
