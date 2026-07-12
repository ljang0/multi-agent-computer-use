#!/bin/bash
#SBATCH --job-name=macu-odyssey
#SBATCH --partition=cpu
#SBATCH --time=08:00:00
#SBATCH --cpus-per-task=8
#SBATCH --mem=16G
#SBATCH --output=slurm-macu-odyssey-%j.out
#SBATCH --error=slurm-macu-odyssey-%j.err
#
# Canonical MyPCBench scoring = Odysseys full-trajectory-per-rubric gemini judge
# (evals/odysseys_eval.py), the same methodology as the public MyPCBench baselines
# (their scores.json carries the same num_screenshots_sent / rubric_results fields).
# Default judge: gemini-3.1-flash-lite-preview (cheap, cost-tracked, resumable).
#
# Submit one per config, e.g.:
#   RUN_DIR=runs/mypcbench_184_macu_qwen sbatch scripts/mypcbench/score_odysseys.sbatch
#
# Writes <RUN_DIR>/mypcbench_odysseys_eval.json (resumable: skips already-scored).

set -uo pipefail
REPO="${MACU_REPO:-${SLURM_SUBMIT_DIR:-$PWD}}"
cd "$REPO"
# .env with GEMINI_API_KEY (configurable; default $REPO/.env).
ENV_FILE="${MYPCBENCH_ENV:-$REPO/.env}"
set -a; [ -f "$ENV_FILE" ] && source "$ENV_FILE"; set +a

RUN_DIR="${RUN_DIR:?set RUN_DIR to a MACU result dir with <task_id>/final_traj/}"
JUDGE_MODEL="${JUDGE_MODEL:-gemini-3.1-flash-lite-preview}"
TASK_SRC="${TASK_SRC:-data/mypcbench/mypcbench_184_odysseys.json}"
NUM_WORKERS="${NUM_WORKERS:-4}"
RUBRIC_CONC="${RUBRIC_CONC:-3}"
# Judge trajectory window. Unset = the judge's own default (100), which is the
# canonical upstream invocation. MyPCBench single-agent runs cap at 100 steps so
# the window is a no-op for them, but a MACU merged trajectory (60 steps x N
# subagents) can exceed it, and only the FIRST 100 steps are judged. Set
# MAX_STEPS=0 (unlimited) + OUT_NAME to produce a sensitivity re-score without
# clobbering the canonical one.
MAX_STEPS="${MAX_STEPS:-}"
OUT_NAME="${OUT_NAME:-mypcbench_odysseys_eval.json}"

echo "=== odysseys scoring $RUN_DIR (model=$JUDGE_MODEL, max_steps=${MAX_STEPS:-default/100}) ==="
python3 evals/odysseys_eval.py \
  --runs-dir "$RUN_DIR" \
  --task-source-json "$TASK_SRC" \
  --model "$JUDGE_MODEL" \
  --num-workers "$NUM_WORKERS" \
  --max-concurrent-rubrics "$RUBRIC_CONC" \
  ${MAX_STEPS:+--max-steps "$MAX_STEPS"} \
  --output "$RUN_DIR/$OUT_NAME"
echo "scoring done -> $RUN_DIR/$OUT_NAME"
