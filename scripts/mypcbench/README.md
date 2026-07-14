# MyPCBench on MACU

Run MACU's multi-agent orchestration (manager → parallel CUA subagents → replan
→ aggregate) on the **MyPCBench** environment, tasks, action space (**bash+cua**)
and prompts.

## How it works

MACU's manager decomposes a MyPCBench task into a DAG and dispatches subagents.
For MyPCBench, each subagent subprocess (`scripts/run_cua_mypcbench.py`) boots
**MyPCBench's own** `MyPCBenchEnv` (QEMU backend, CoW overlay, self-allocated
host ports) and runs **MyPCBench's bash+cua agent** (`qwen_cuabash` by default) with
**MyPCBench's prompts** — so the action space and prompts are exactly MyPCBench's.
MACU keeps orchestration/replan/aggregation; evaluation is offline via the
canonical **Odysseys full-trajectory-per-rubric** Gemini judge (see step 4).

No Docker is needed (we use the QEMU backend); requires `/dev/kvm`, `qemu-img`,
`qemu-system-x86_64`, OVMF firmware, and the base qcow2.

## 1. Build the task file (canonical 184-task set)

Both inputs are read-only, and both live in your MyPCBench checkouts — pass them as
flags or export `$MYPCBENCH_FULL_TASKS` / `$MYPCBENCH_SCORES`:

```bash
python scripts/mypcbench/build_tasks.py \
  --full-tasks <MyPCBench>/tasks/final/mypcbench_184_full.json \
  --scores     <MyPCBench-results>/<baseline-agent>/scores.json
#  -> data/mypcbench/mypcbench_184.json           (runner input)
#  -> data/mypcbench/mypcbench_184_odysseys.json  (canonical-judge task-source)
# Wrote 184 tasks (1191 rubric criteria)
```

`--full-tasks` supplies each task's instruction and rubric grading spec; `--scores` is
any published MyPCBench baseline, used only to pin the exact 184 ids and their
`category_v2`. Both output files live under `data/` (gitignored) — regenerate rather
than commit them.

## 2. Serve the Qwen subagent (GPU)

```bash
sbatch scripts/mypcbench/serve_qwen.sbatch          # general GPU partition, vLLM
# log prints: export OPENAI_BASE_URL=http://<node>:8000/v1
```

The served model must be a Qwen **vision-language** checkpoint (subagents send
screenshots). The MyPCBench `cua_bash` baseline used `qwen3.5-35b-a3b`.

## 3. Run the baselines

```bash
set -a && source .env && set +a   # your .env: GEMINI_API_KEY, ANTHROPIC_API_KEY
export OPENAI_BASE_URL=http://<gpu-node>:8000/v1
export MYPCBENCH_HARNESS=<MyPCBench>/agent-harness   # required
export MYPCBENCH_QCOW2=<path>/mypcbench.qcow2        # required

# The CUA subprocess has its own wall clock, and it must scale with --max_steps
# (~23s per Qwen3.5 GUI step) or it truncates the run before the step budget is
# spent -- its 1800s default silently caps anything past ~75 steps. Rule of thumb:
# ~42s/step + 10min of boot/slack. The sbatch wrappers derive it for you.

# (a) Single-agent baseline (no manager). 100 steps = MyPCBench's canonical budget.
MYPCBENCH_TASK_TIME_LIMIT=4800 \
python run_macu.py data/mypcbench/mypcbench_184.json \
  --result-dir runs/mypcbench_184_single_qwen \
  --no-manager --cua-provider qwen --max-parallelism 3 \
  --max-task-timeout 6600 --max-subtask-timeout 6600 \
  -- --model Qwen/Qwen3.5-35B-A3B --max_steps 100

# (b) Full MACU multi-agent. --max_steps is PER SUBAGENT, and MACU runs N of them,
# so 60 (not 100) keeps its total step budget from ballooning to 100*N against the
# single agent's 100. This is what the reported results in RESULTS.md were run with.
MYPCBENCH_TASK_TIME_LIMIT=3120 \
python run_macu.py data/mypcbench/mypcbench_184.json \
  --result-dir runs/mypcbench_184_macu_qwen \
  --manager-provider anthropic --manager-model claude-opus-4-6 \
  --cua-provider qwen --max-parallelism 3 \
  --max-task-timeout 4920 --max-subtask-timeout 4920 \
  -- --model Qwen/Qwen3.5-35B-A3B --max_steps 60
```

The `run_baseline.sbatch` wrapper applies these two defaults for you
(`MODE=single` → 100, `MODE=multi` → 60/subagent) and derives the wall clocks.

> **Three timeouts stack, and the smallest one wins.** Get the order wrong and agents
> are killed mid-task while the run still reports success:
>
> | cap | default | what it kills |
> |---|---|---|
> | `$MYPCBENCH_TASK_TIME_LIMIT` | 1800s | the CUA subprocess's own step loop |
> | `--max-subtask-timeout` | **3600s** | the orchestrator `terminate()`s the subagent |
> | `--max-task-timeout` | 5400s | the orchestrator abandons the whole task |
>
> They must be ordered `TASK_TIME_LIMIT < max-subtask-timeout <= max-task-timeout`. At
> 100 steps (~23s/step) a subagent needs ~4800s, so **both** orchestrator caps must be
> raised — the 3600s `--max-subtask-timeout` is the easy one to miss, and it truncates
> silently: the subprocess is SIGTERM'd, so nothing appears in its own log.

Score both with the canonical judge in **step 4** (do not use `run_eval.py` for
reported numbers). On SLURM, run a fleet of shared-result-dir workers instead of
the raw `python run_macu.py` above via `run_baseline.sbatch`
(`MODE={single,multi} RESULT_DIR=... OPENAI_BASE_URL=... sbatch ...`).

## 4. Score (canonical judge)

Scoring is offline over each run's merged `final_traj/`. The **canonical** judge
is the Odysseys **full-trajectory-per-rubric** Gemini judge — the same
methodology as the public MyPCBench baselines (their `scores.json` carries the
same `num_screenshots_sent` / `rubric_results` fields). It judges each rubric
once against the whole trajectory (all screenshots), defaults to
`gemini-3.1-flash-lite-preview`, and tracks cost.

```bash
set -a && source .env && set +a   # your .env: GEMINI_API_KEY, ANTHROPIC_API_KEY
RUN_DIR=runs/mypcbench_184_macu_qwen sbatch scripts/mypcbench/score_odysseys.sbatch
# or directly (--max-steps 0 = judge the WHOLE trajectory; see the warning below):
python evals/odysseys_eval.py --runs-dir runs/mypcbench_184_macu_qwen \
  --task-source-json data/mypcbench/mypcbench_184_odysseys.json \
  --model gemini-3.1-flash-lite-preview --max-steps 0 \
  --output runs/mypcbench_184_macu_qwen/mypcbench_odysseys_eval_untruncated.json
```

> **Two judge hazards. Both fail silently, and both have produced wrong numbers here.**
>
> **1. `--max-steps` truncates from the front.** The judge keeps rows with
> `step_num <= max_steps`, so its default of `100` shows the judge only the *first*
> 100 steps — never the end, where the deliverable is. A MACU merged trajectory is
> `max_steps × N subagents` (mean 113–130), so much of it goes unjudged; and even a
> 100-step single-agent run reaches `step_num` **101**, so the default drops its final
> row. `score_odysseys.sbatch` therefore defaults to `MAX_STEPS=0` (unlimited). Pass
> `MAX_STEPS=100 OUT_NAME=...` to reproduce the judge's own default as a sensitivity check.
>
> **2. Any per-rubric exception becomes a score of 0.** A rate limit, a depleted API
> balance, a transport error — `odysseys_eval.py` catches it and records a *failed
> rubric*, with no retry. The summary counts errored **tasks**, not rubrics, so it
> reports `errored_tasks: 0` and the job exits `COMPLETED` even when every rubric
> failed. `score_odysseys.sbatch` runs a verification pass and **exits non-zero** if any
> rubric errored — never trust the summary alone. If a run is contaminated, **rename the
> output file** before re-scoring: the judge's resume logic keys on `run_dir` and will
> otherwise skip tasks whose `rubric_scores` are populated with those zeros. Score cells
> **sequentially at low concurrency** (`NUM_WORKERS=2 RUBRIC_CONC=2`) — they share one
> API quota.

Writes `mypcbench_odysseys_eval_untruncated.json` (`summary.average_rubric_score`,
`perfect_task_rate`, `by_level`, `total_cost_usd`). Resumable — re-running skips
already-scored tasks. Note `average_rubric_score` here is the **unweighted** mean
of binary per-rubric outcomes (rubric `weight`s are ignored by this judge; the
per-step `run_eval.py` applies them, so the two "average" numbers differ).

> **Cost note:** use a flash/flash-lite judge, and expect real cost. This judge
> re-sends every screenshot once **per rubric**, so image volume scales with
> (rubrics × screenshots) per task — a full 4-config × 184-task pass was ~$120 on
> `gemini-3.1-flash-lite`. `gemini-2.5-pro` is a reasoning model (~14× the
> per-token cost, large hidden thinking tokens) and runs into the hundreds of
> dollars — do **not** default to it.

**Alternate (per-step) judge:** `run_eval.py` ports MyPCBench's per-step rubric
judge (grades every step, `max` over steps) and writes `mypcbench_summary.json`.
It is **not** the public methodology, so its numbers aren't leaderboard-comparable;
keep it only for per-step diagnostics. It defaults to `gemini-3.1-flash-lite`.

## Smoke test (no GPU needed)

Validate env boot + runner I/O with the dummy agent (returns DONE immediately):

```bash
export MYPCBENCH_HARNESS=<MyPCBench>/agent-harness
export MYPCBENCH_QCOW2=<path>/mypcbench.qcow2
# a one-item task file (any task from the 184-task set)
python -c "import json;t=json.load(open('data/mypcbench/mypcbench_184.json'));json.dump(t[0],open('/tmp/one.json','w'))"

python scripts/run_cua_mypcbench.py \
  --task-json /tmp/one.json --result-dir /tmp/smoke \
  --agent-type dummy --model dummy --max-steps 2 --container-name macu-smoke
```

## Knobs

- `--mypcbench-agent-type {qwen_cuabash,claude_cuabash,openai_cuabash}` — subagent action stack
- `--mypcbench-qcow2 PATH` — base image (required; or set `$MYPCBENCH_QCOW2`)
- `--mypcbench-harness PATH` — MyPCBench `agent-harness` checkout (`$MYPCBENCH_HARNESS`)
- judge model (canonical): `odysseys_eval.py --model gemini-3.1-flash-lite-preview`

Cluster-local source paths are overridable via env: `$MYPCBENCH_HARNESS`,
`$MYPCBENCH_QCOW2`, `$MYPCBENCH_FULL_TASKS`, `$MYPCBENCH_SCORES`, `$MYPCBENCH_ROOT`.

Note: `--enable-manager-followup` (mid-task manager review) is **not** wired for
MyPCBench subtasks — they run to completion then aggregate.

## Files

| File | Role |
| --- | --- |
| `HANDOFF.md` | State of the work, how to resume a partial run or re-score a subset, traps |
| `build_tasks.py` | Build `mypcbench_184.json` (+ `_odysseys.json`) from the canonical set + rubrics |
| `../run_cua_mypcbench.py` | Per-subtask runner: MyPCBench QEMU env + bash+cua agent |
| `serve_qwen.sbatch` | vLLM server for the Qwen subagent on the GPU partition |
| `run_baseline.sbatch` | SLURM array fleet: `MODE={single,multi}` shared-result-dir workers |
| `run_rerun.sbatch` | SLURM array worker: claim + run incomplete tasks against a vLLM endpoint |
| `score_odysseys.sbatch` | **Canonical** scoring: `../../evals/odysseys_eval.py` (full-traj-per-rubric, Gemini) |
| `run_eval.py` / `score_baselines.sbatch` | Alternate per-step rubric judge (diagnostics only) |
