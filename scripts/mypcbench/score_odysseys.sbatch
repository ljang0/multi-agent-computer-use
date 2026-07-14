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
# Writes <RUN_DIR>/$OUT_NAME (default mypcbench_odysseys_eval_untruncated.json;
# resumable: skips already-scored tasks).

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
# Judge trajectory window. Default 0 = UNLIMITED, i.e. judge the whole trajectory.
# This is the headline setting (see RESULTS.md) because it is the only window that
# discards no data. The judge's OWN default is 100, which keeps rows with
# step_num <= 100 -- and that truncates:
#   * a MACU merged trajectory (60 steps x N subagents, mean 113-130), judging only
#     its FIRST 100 steps and penalizing decomposition; and
#   * even a 100-step single-agent run, whose final_traj reaches step_num 101, so the
#     LAST row -- the closing action and DONE response -- is dropped.
# Set MAX_STEPS=100 to reproduce the judge's upstream default as a sensitivity check
# (pair it with OUT_NAME so it doesn't clobber the headline file).
MAX_STEPS="${MAX_STEPS:-0}"
OUT_NAME="${OUT_NAME:-mypcbench_odysseys_eval_untruncated.json}"

echo "=== odysseys scoring $RUN_DIR (model=$JUDGE_MODEL, max_steps=$MAX_STEPS) ==="
python3 evals/odysseys_eval.py \
  --runs-dir "$RUN_DIR" \
  --task-source-json "$TASK_SRC" \
  --model "$JUDGE_MODEL" \
  --num-workers "$NUM_WORKERS" \
  --max-concurrent-rubrics "$RUBRIC_CONC" \
  ${MAX_STEPS:+--max-steps "$MAX_STEPS"} \
  --output "$RUN_DIR/$OUT_NAME"

# The judge turns ANY per-rubric exception -- rate limit, depleted billing, transport
# error -- into a silently failed rubric scored 0 (odysseys_eval.py:310-311), with no
# retry. Its summary counts errored *tasks*, not rubrics, so it reports 0 and a wholly
# failed run still looks clean and exits COMPLETED. Never trust the summary: verify.
python3 - "$RUN_DIR/$OUT_NAME" <<'PY'
import json, sys
path = sys.argv[1]
tasks = json.load(open(path)).get("tasks", [])
bad = [(t.get("task_id"), r.get("rubric_id"), (r.get("final_reasoning") or "")[:90])
       for t in tasks for r in (t.get("rubric_results") or [])
       if str(r.get("final_reasoning") or "").startswith("Error judging rubric")]
total = sum(len(t.get("rubric_results") or []) for t in tasks)
print(f"[verify] {len(tasks)} tasks, {total} rubrics, {len(bad)} errored")
if bad:
    for tid, rid, why in bad[:5]:
        print(f"  {tid} {rid}: {why}")
    print(f"\nCONTAMINATED: {len(bad)}/{total} rubrics were scored 0 by an exception, "
          f"not by the judge. Do NOT use these scores.\nQuarantine the file (renaming it "
          f"is required -- the judge's resume logic keys on run_dir and will happily skip\n"
          f"tasks whose rubric_scores are populated with these zeros), then re-run at lower "
          f"concurrency.", file=sys.stderr)
    sys.exit(1)
print("[verify] clean")
PY
# This script is `set -uo pipefail`, not `set -e`, and the trailing echo would
# otherwise mask a failed verify -- the job would report COMPLETED on a fully
# contaminated eval file, which is the exact failure this guard exists to catch.
verify_rc=$?
[ "$verify_rc" -eq 0 ] || exit "$verify_rc"
echo "scoring done -> $RUN_DIR/$OUT_NAME"
