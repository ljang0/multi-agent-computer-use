#!/bin/bash
#SBATCH --job-name=macu-mypcbench
#SBATCH --partition=array
#SBATCH --array=0-15%16
#SBATCH --time=12:00:00
#SBATCH --cpus-per-task=10
#SBATCH --mem=48G
#SBATCH --requeue
#SBATCH --output=slurm-macu-mypcbench-%A_%a.out
#SBATCH --error=slurm-macu-mypcbench-%A_%a.err
#
# Run the MyPCBench 184-task MACU baseline as a fleet of run_macu workers that
# share ONE result-dir. MACU's atomic per-task claim files (.claimed) dedupe
# work across array elements, so each worker just claims+runs whatever tasks are
# free. Each worker boots its subagents' QEMU VMs locally (needs /dev/kvm).
#
# The Qwen subagent endpoint (OPENAI_BASE_URL) and (for multi-agent) the manager
# Anthropic key are SHARED — start the vLLM server first (serve_qwen.sbatch) and
# export its URL.
#
# Submit (single-agent baseline):
#   MODE=single RESULT_DIR=runs/mypcbench_184_single_qwen \
#   OPENAI_BASE_URL=http://<vllm-node>:8000/v1 \
#   sbatch scripts/mypcbench/run_baseline.sbatch
#
# Submit (full MACU multi-agent):
#   MODE=multi RESULT_DIR=runs/mypcbench_184_macu_qwen \
#   OPENAI_BASE_URL=http://<vllm-node>:8000/v1 \
#   sbatch scripts/mypcbench/run_baseline.sbatch
#
# After all array elements finish, score with the CANONICAL judge:
#   RUN_DIR=$RESULT_DIR sbatch scripts/mypcbench/score_odysseys.sbatch
# (run_eval.py is a per-step secondary judge — do not use it for reported numbers.)

set -uo pipefail

# Repo checkout: submission dir by default (sbatch is run from the repo root),
# overridable via $MACU_REPO. No hardcoded paths.
REPO="${MACU_REPO:-${SLURM_SUBMIT_DIR:-$PWD}}"
cd "$REPO"

MODE="${MODE:-single}"
TASKS_FILE="${TASKS_FILE:-data/mypcbench/mypcbench_184.json}"
RESULT_DIR="${RESULT_DIR:-runs/mypcbench_184_${MODE}_qwen}"
MODEL="${MODEL:-Qwen/Qwen3.5-35B-A3B}"
# Step budget. These are PER AGENT, so the two modes are not the same knob:
#   single: 100 = MyPCBench's canonical per-task budget, and what its published
#           baselines use. This is the number a single agent is entitled to.
#   multi:  60 PER SUBAGENT. MACU already commands N subagents, so a per-subagent
#           budget of 100 would hand it 100*N total steps against the single
#           agent's 100 and inflate the architecture effect. 60 is what the
#           reported MACU results in RESULTS.md were run with; keep it to
#           reproduce them.
# Override MAX_STEPS explicitly to sweep this.
if [ "$MODE" = "single" ]; then
  MAX_STEPS="${MAX_STEPS:-100}"
else
  MAX_STEPS="${MAX_STEPS:-60}"
fi
MAX_PAR="${MAX_PAR:-2}"           # concurrent subagent VMs per worker (core-bound)
# The CUA subprocess's wall clock must scale with MAX_STEPS or it truncates the run
# before the step budget is spent: a Qwen3.5 GUI step costs ~23s, so 100 steps needs
# ~40min of headroom, well past run_cua_mypcbench.py's 1800s default. Derived here
# (~42s/step + 10min boot/slack) unless the caller pins it explicitly.
export MYPCBENCH_TASK_TIME_LIMIT="${MYPCBENCH_TASK_TIME_LIMIT:-$(( MAX_STEPS * 42 + 600 ))}"
# run_macu's own per-task cap sits ABOVE the subprocess wall clock and must not undercut
# it, or tasks are killed mid-run (its 5400s default does exactly that at 100 steps under
# vLLM contention). Give the orchestrator headroom over the subprocess limit.
MAX_TASK_TIMEOUT="${MAX_TASK_TIMEOUT:-$(( MYPCBENCH_TASK_TIME_LIMIT + 1800 ))}"
MANAGER_PROVIDER="${MANAGER_PROVIDER:-anthropic}"
MANAGER_MODEL="${MANAGER_MODEL:-claude-opus-4-6}"
QCOW2="${MYPCBENCH_QCOW2:?set MYPCBENCH_QCOW2 to the base qcow2 image}"
# run_macu reads $MYPCBENCH_HARNESS as the --mypcbench-harness default; require it.
: "${MYPCBENCH_HARNESS:?set MYPCBENCH_HARNESS to the MyPCBench agent-harness checkout}"

# Credentials (Anthropic for the manager; OpenAI key is a dummy for local vLLM).
# Configurable, no hardcoding:
#   $MYPCBENCH_ENV     .env with API keys                 (default: $REPO/.env)
#   $MYPCBENCH_VM_ENV  exports MYPCBENCH_OVMF_*/QCOW2 etc  (optional)
ENV_FILE="${MYPCBENCH_ENV:-$REPO/.env}"
set -a; [ -f "$ENV_FILE" ] && source "$ENV_FILE"; set +a
export OPENAI_BASE_URL="${OPENAI_BASE_URL:?set OPENAI_BASE_URL to the vLLM endpoint}"

# When the manager itself runs on a local vLLM (MANAGER_PROVIDER=openai), it needs an
# endpoint distinct from (or same as) the subagent's OPENAI_BASE_URL. MACU's call_openai
# honors MACU_MANAGER_BASE_URL for manager calls; default it to the subagent endpoint so
# an all-Qwen run (manager+subagents on one server) just works. Must come AFTER the
# OPENAI_BASE_URL default above, or `set -u` aborts when it arrives via the .env.
if [ "$MANAGER_PROVIDER" = "openai" ]; then
  export MACU_MANAGER_BASE_URL="${MACU_MANAGER_BASE_URL:-$OPENAI_BASE_URL}"
  # A self-hosted manager on a contended vLLM can exceed the OpenAI client's 600s
  # default on a long aggregate/replan call, which fails the whole task.
  export MACU_MANAGER_TIMEOUT="${MACU_MANAGER_TIMEOUT:-1800}"
fi

# Image firmware env (env.sh exports MYPCBENCH_OVMF_CODE/VARS/QCOW2 matched to the
# image; MYPCBENCH_QEMU_EXTRACTED lets env.py's OVMF auto-discovery fall back to an
# extracted-RPM tree). qemu-system-x86_64 must be on PATH.
if [ -n "${MYPCBENCH_VM_ENV:-}" ] && [ -f "$MYPCBENCH_VM_ENV" ]; then
  set -a; source "$MYPCBENCH_VM_ENV"; set +a
fi
export MYPCBENCH_QEMU_EXTRACTED="${MYPCBENCH_QEMU_EXTRACTED:-}"

echo "worker array=$SLURM_ARRAY_TASK_ID host=$(hostname) mode=$MODE result=$RESULT_DIR endpoint=$OPENAI_BASE_URL"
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
