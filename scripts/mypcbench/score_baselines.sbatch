#!/bin/bash
#SBATCH --job-name=macu-score
#SBATCH --partition=cpu
#SBATCH --time=12:00:00
#SBATCH --cpus-per-task=8
#SBATCH --mem=16G
#SBATCH --output=slurm-macu-score-%j.out
#SBATCH --error=slurm-macu-score-%j.err
#
# Auto-score the MyPCBench MACU baselines with the per-step rubric judge once the
# baseline array jobs finish. Submit with a dependency on both arrays:
#
#   sbatch --dependency=afterany:<single_jobid>:<multi_jobid> \
#          scripts/mypcbench/score_baselines.sbatch
#
# Writes mypcbench_summary.json into each run dir.

set -uo pipefail
REPO="${MACU_REPO:-${SLURM_SUBMIT_DIR:-$PWD}}"
cd "$REPO"
ENV_FILE="${MYPCBENCH_ENV:-$REPO/.env}"
set -a; [ -f "$ENV_FILE" ] && source "$ENV_FILE"; set +a

# Optional judge-endpoint overrides (for Gemini / other OpenAI-compatible judges):
#   JUDGE_MODEL=gemini-2.5-pro
#   JUDGE_BASE_URL=https://generativelanguage.googleapis.com/v1beta/openai/
#   JUDGE_API_KEY_ENV=GEMINI_API_KEY
EXTRA=()
[ -n "${JUDGE_BASE_URL:-}" ] && EXTRA+=(--base-url "$JUDGE_BASE_URL")
[ -n "${JUDGE_API_KEY_ENV:-}" ] && EXTRA+=(--api-key-env "$JUDGE_API_KEY_ENV")

for RUN in "${RUN_DIRS:-runs/mypcbench_184_single_qwen runs/mypcbench_184_macu_qwen}"; do
  for d in $RUN; do
    if [ -d "$d" ]; then
      echo "=== scoring $d  (model=${JUDGE_MODEL:-gemini-3.1-flash-lite}) ==="
      python3 scripts/mypcbench/run_eval.py --run-dir "$d" \
        --model "${JUDGE_MODEL:-gemini-3.1-flash-lite}" \
        --max-concurrent-runs "${JUDGE_CONC:-12}" \
        --max-concurrent-steps "${JUDGE_STEP_CONC:-8}" \
        "${EXTRA[@]}" || echo "eval failed for $d"
    fi
  done
done
echo "scoring done"
