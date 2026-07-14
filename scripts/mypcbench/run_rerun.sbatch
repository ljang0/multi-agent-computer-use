#!/bin/bash
#SBATCH --job-name=macu-mypc-rerun
#SBATCH --partition=array
#SBATCH --array=0-7%8
#SBATCH --time=1-00:00:00
#SBATCH --cpus-per-task=24
#SBATCH --mem=96G
#SBATCH --requeue
#SBATCH --output=slurm-macu-mypc-rerun-%A_%a.out
#SBATCH --error=slurm-macu-mypc-rerun-%A_%a.err
#
# Re-run ONLY the timed-out MyPCBench tasks under a RAISED budget:
#   --max-parallelism (default 4) and --max-task-timeout (default 10800s / 3h).
# ALL manager-strategy knobs (max-replans, spare-capacity, max_steps, settle) stay
# at MACU defaults so we isolate the budget/throughput effect.
#
# The timed-out task dirs must be MOVED OUT of the result-dir first (to a backup),
# so MACU's claim files no longer block them and workers re-claim them fresh.
# Completed task dirs stay in place (their .claimed blocks re-running).
#
# Submit (per run):
#   MODE=multi RESULT_DIR=... MANAGER_PROVIDER=... MANAGER_MODEL=... MODEL=... \
#   OPENAI_BASE_URL=http://<vllm>:8000/v1 \
#   sbatch --array=0-N%N scripts/mypcbench/run_rerun.sbatch

set -uo pipefail

# Repo checkout: submission dir by default (sbatch is run from the repo root),
# overridable via $MACU_REPO. No hardcoded paths.
REPO="${MACU_REPO:-${SLURM_SUBMIT_DIR:-$PWD}}"
cd "$REPO"

MODE="${MODE:-multi}"
TASKS_FILE="${TASKS_FILE:-data/mypcbench/mypcbench_184.json}"
RESULT_DIR="${RESULT_DIR:?set RESULT_DIR}"
MODEL="${MODEL:-Qwen/Qwen3.5-35B-A3B}"
# PER-AGENT step budget, so the modes differ: single gets MyPCBench's canonical 100;
# multi gets 60 PER SUBAGENT (MACU already has N of them -- 100 each would hand it
# 100*N total against the single agent's 100). 60 is what RESULTS.md's MACU cells ran.
if [ "$MODE" = "single" ]; then
  MAX_STEPS="${MAX_STEPS:-100}"
else
  MAX_STEPS="${MAX_STEPS:-60}"
fi
MAX_PAR="${MAX_PAR:-4}"                       # RAISED: 4 concurrent subagent VMs
MAX_TASK_TIMEOUT="${MAX_TASK_TIMEOUT:-10800}" # RAISED: 3h per-task wall-clock cap
# The CUA subprocess's own wall clock must scale with MAX_STEPS (~23s/GUI step for
# Qwen3.5) or it truncates the run before the step budget is spent; its 1800s default
# silently caps anything past ~75 steps. Must stay under MAX_TASK_TIMEOUT.
export MYPCBENCH_TASK_TIME_LIMIT="${MYPCBENCH_TASK_TIME_LIMIT:-$(( MAX_STEPS * 42 + 600 ))}"
MANAGER_PROVIDER="${MANAGER_PROVIDER:-anthropic}"
MANAGER_MODEL="${MANAGER_MODEL:-claude-opus-4-6}"
# Base VM image — required; must match the rest of the result set.
QCOW2="${MYPCBENCH_QCOW2:?set MYPCBENCH_QCOW2 to the base qcow2 image}"
# run_macu reads $MYPCBENCH_HARNESS as the --mypcbench-harness default; require it.
: "${MYPCBENCH_HARNESS:?set MYPCBENCH_HARNESS to the MyPCBench agent-harness checkout}"

if [ "$MANAGER_PROVIDER" = "openai" ]; then
  export MACU_MANAGER_BASE_URL="${MACU_MANAGER_BASE_URL:-$OPENAI_BASE_URL}"
  # A self-hosted manager on a contended vLLM can exceed the OpenAI client's 600s
  # default on a long aggregate/replan call, which fails the whole task.
  export MACU_MANAGER_TIMEOUT="${MACU_MANAGER_TIMEOUT:-1800}"
fi

# Credentials + VM firmware env, all via configurable paths (no hardcoding):
#   $MYPCBENCH_ENV     .env with GEMINI/ANTHROPIC keys   (default: $REPO/.env)
#   $MYPCBENCH_VM_ENV  exports MYPCBENCH_OVMF_*/QCOW2 etc (optional)
ENV_FILE="${MYPCBENCH_ENV:-$REPO/.env}"
set -a; [ -f "$ENV_FILE" ] && source "$ENV_FILE"; set +a
export OPENAI_BASE_URL="${OPENAI_BASE_URL:?set OPENAI_BASE_URL to the vLLM endpoint}"
if [ -n "${MYPCBENCH_VM_ENV:-}" ] && [ -f "$MYPCBENCH_VM_ENV" ]; then
  set -a; source "$MYPCBENCH_VM_ENV"; set +a
fi
export MYPCBENCH_QEMU_EXTRACTED="${MYPCBENCH_QEMU_EXTRACTED:-}"

echo "worker array=$SLURM_ARRAY_TASK_ID host=$(hostname) mode=$MODE result=$RESULT_DIR par=$MAX_PAR timeout=$MAX_TASK_TIMEOUT endpoint=$OPENAI_BASE_URL"
test -r /dev/kvm && echo "kvm ok" || echo "WARNING: no /dev/kvm on $(hostname)"

COMMON=( "$TASKS_FILE"
  --result-dir "$RESULT_DIR"
  --cua-provider qwen
  --max-parallelism "$MAX_PAR"
  --max-task-timeout "$MAX_TASK_TIMEOUT"
  --max-subtask-timeout "$MAX_TASK_TIMEOUT"
  --mypcbench-agent-type qwen_cuabash
  --mypcbench-qcow2 "$QCOW2" )

if [ "$MODE" = "single" ]; then
  python3 run_macu.py "${COMMON[@]}" --no-manager \
    -- --model "$MODEL" --max_steps "$MAX_STEPS"
else
  python3 run_macu.py "${COMMON[@]}" \
    --manager-provider "$MANAGER_PROVIDER" --manager-model "$MANAGER_MODEL" \
    -- --model "$MODEL" --max_steps "$MAX_STEPS"
fi

echo "worker $SLURM_ARRAY_TASK_ID done"
