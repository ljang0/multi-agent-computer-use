# MACU on MyPCBench — results

All numbers are the canonical **184-task** MyPCBench rubric set, scored with MACU's own
Odysseys judge (`evals/odysseys_eval.py`, `gemini-3.1-flash-lite-preview`, full trajectory
per rubric). The judge file is byte-for-byte identical to `upstream/master` — verified with
`git diff upstream/master HEAD -- evals/odysseys_eval.py` (empty).

> **Data integrity:** every cell below — canonical and untruncated — is now **184/184 tasks,
> 1191/1191 rubrics, 0 judge errors**. An earlier untruncated pass was contaminated (8.5–12.4%
> of rubrics hit `429 RESOURCE_EXHAUSTED` and were silently scored 0); it has been re-judged
> with the same canonical judge at lower concurrency. See "Judge quota contamination" for what
> went wrong and how to avoid it.

> ## ⚠ The architecture effect below is OVERSTATED and pending a re-run
>
> `--max-subtask-timeout` (`run_macu.py`, default **3600s**) sits between the two caps the
> sbatch wrappers derived, and it is the binding one: the orchestrator `terminate()`s the CUA
> subprocess, so nothing appears in the subprocess's own log and the run reports success.
>
> Measured in the exact run dirs reported here:
>
> | cell | cut off by the 3600s cap before spending its step budget |
> |---|---|
> | single Qwen3.5 (100-step) | **19%** (35/182), median stop at step **67** of 100 |
> | single Qwen3.6 (100-step) | **19%** (35/184), median stop at step **73** of 100 |
> | every MACU cell | **0%** — its subagents run 60 steps (~1380s), far under the cap |
>
> So the cap truncated **only the single-agent baseline** — the denominator of every
> architecture comparison. The single-agent numbers (0.344 / 0.477) are biased **low**, and the
> MACU − single deltas are biased **high** by an unmeasured amount. This also plausibly explains
> why our 100-step Qwen3.5 single agent (0.344) undershoots the public reference (0.425).
>
> **The manager comparison (Opus vs Qwen) is unaffected** — both arms are MACU cells, neither was
> truncated, and the comparison is within-architecture.
>
> Fixed in the wrappers (`--max-subtask-timeout` is now passed and the three-cap ordering is
> documented). The single-agent cells must be re-run and re-scored before the architecture
> numbers can be trusted.

## Headline numbers — untruncated judge

**Headline = `--max-steps 0` (untruncated).** It is the only window that judges every cell's
*complete* trajectory and discards no data. The judge's default 100-step window is not a neutral
alternative: it truncates MACU's merged trajectory (60 steps × N subagents, mean 113–130) while
leaving the single agent nearly whole, and it even clips the final row off the 100-step single
agent runs, which reach `step_num` 101 (issue 10). Both single-agent and multi-agent cells below
are scored the same way.

Single-agent = `--no-manager`, **100 steps** (MyPCBench's canonical budget, and what its
published baselines use). MACU = **60 steps per subagent**, with 3.7–5.9 subagents per task.

These budgets are deliberately asymmetric, and it matters: `--max_steps` is a *per-agent*
number, so giving MACU's subagents 100 each would hand it 100 × N total steps against the single
agent's 100. Even at 60 it still commands ~2–4× the total step budget (confound 3) — the
`run_baseline.sbatch` defaults encode exactly this (`MODE=single` → 100, `MODE=multi` → 60), so
running the wrapper with its defaults reproduces the table below.

| config | CUA | manager | rubric | perfect |
|---|---|---|---|---|
| single (100 steps) | Qwen3.5-35B-A3B | — | 0.344 | 6.5% |
| single (100 steps) | Qwen3.6-27B | — | 0.477 | 16.8% |
| MACU | Qwen3.5 | Opus-4.6 | 0.576 | 24.5% |
| MACU | Qwen3.5 | Qwen (self-hosted) | **0.635** | 20.7% |
| MACU | Qwen3.6 | Opus-4.6 | 0.629 | **28.3%** |
| MACU | Qwen3.6 | Qwen (self-hosted) | 0.605 | 21.7% |

Public MyPCBench reference (single-agent, 100 steps, binary rubrics):
`qwen3.5-35b-a3b-cua_bash` = 0.425 / 7.6%. Our 100-step Qwen3.5 single agent scores 0.344.

### Architecture effect — MACU beats a fair single agent in all four cells

Paired bootstrap (10k, seed 0) against the 100-step single-agent baseline. Noise floor ±0.047.

| CUA | manager | Δ rubric | 95% CI | |
|---|---|---|---|---|
| Qwen3.5 | Qwen | **+0.291** | [+0.234, +0.348] | SIG |
| Qwen3.5 | Opus | **+0.232** | [+0.169, +0.294] | SIG |
| Qwen3.6 | Opus | **+0.152** | [+0.093, +0.208] | SIG |
| Qwen3.6 | Qwen | **+0.128** | [+0.073, +0.184] | SIG |

All four are 3–6× the noise floor. **The win is ~2× larger on the weaker CUA** (+0.23/+0.29 on
Qwen3.5 vs +0.13/+0.15 on Qwen3.6): MACU's value is concentrated where the base agent is weak.

> **Two caveats that both cut in MACU's favor — do not quote the table without them.**
>
> 1. **Untruncated gives MACU 2–5× more judged trajectory** than the single agent (issue 4). Some
>    of the +0.13…+0.29 is simply more work being seen by the judge, not better work.
> 2. **The Qwen3.6 result is window-sensitive.** Under the judge's default 100-step window the
>    Qwen3.6 advantage *vanishes*: +0.009 [−0.045, +0.062] (ns) with the Opus manager and
>    +0.005 [−0.046, +0.055] (ns) with the Qwen manager — a fair single Qwen3.6 agent (0.477)
>    matches MACU (0.486 / 0.482) outright. The Qwen3.5 win survives both windows
>    (+0.077 canonical, +0.232 untruncated; both SIG) and is the only *robust* architecture result.

### More steps do not fix a stuck agent

The 60-step single-agent runs (Qwen3.5 0.360 / 0.313 across two identical runs, Qwen3.6 0.419)
were *intended* to be 100-step runs — `run_macu.py` silently discarded the `--max_steps 100` we
passed (issue 2). The accident turned into the most useful control in the project:

| CUA | 60 → 100 steps | |
|---|---|---|
| Qwen3.5 | +0.031 [−0.014, +0.077] / −0.016 [−0.064, +0.032] vs the two 60-step replicates | **ns** |
| Qwen3.6 | +0.059 [+0.014, +0.103] | SIG (barely — noise floor is 0.047) |

Qwen3.5 hits the 100-step cap on **47%** of tasks and still gains nothing from the extra 40
steps: it is not step-starved, it is **stuck** — the extra budget is spent flailing. So the
step-budget confound does **not** explain MACU's advantage, and this is consistent with the
failure taxonomy below (the dominant single-agent modes are *wrong/incomplete data* and *never
reached the app*, not productive work cut short). Qwen3.6, which hits the cap on only 18% of
tasks, does convert extra steps into score — but only just past the noise floor.

## Significance — the manager buys nothing; the architecture buys something, unevenly

Two of the single-agent runs turned out to be the *same configuration* run twice, which gives a
**measured run-to-run noise floor**:

| comparison | mean diff | 95% CI (paired bootstrap, 10k, seed 0) |
|---|---|---|
| **noise floor** — Qwen3.5 single, run B − run A (identical config) | **+0.047** | [−0.001, +0.095] |
| manager: Opus − Qwen, Qwen3.5 CUA (canonical) | −0.095 | [−0.148, −0.041] |
| manager: Opus − Qwen, Qwen3.5 CUA (untruncated) | −0.059 | [−0.114, −0.003] |
| manager: Opus − Qwen, Qwen3.6 CUA (canonical) | +0.004 | [−0.042, +0.052] |
| manager: Opus − Qwen, Qwen3.6 CUA (untruncated) | +0.024 | [−0.024, +0.070] |
| architecture: MACU − single **(100-step, fair; untruncated)** | +0.128 … +0.291 | all 4 cells SIG (but Qwen3.6 is ns under the canonical window) |

**The manager effect changes sign between CUAs** (−0.059 on Qwen3.5, +0.024 on Qwen3.6) and is
the size of a rerun. There is no consistent manager benefit anywhere; on Qwen3.5 there is a
consistent manager *penalty*, reproduced under both judge windows. A $125 Opus manager does not
beat a $0 self-hosted Qwen manager.

The **architecture** effect is real but not uniform. Against the fair 100-step baseline it is a
robust +0.08 … +0.29 on Qwen3.5 (significant under both judge windows) but only +0.01 … +0.15 on
Qwen3.6, where canonical judging makes it vanish. Earlier drafts of this file reported a flat
"+0.19 … +0.28 in all four cells" — that was measured against the **60-step** single agent and
overstated the result; it is superseded.

The deeper problem is that **the benchmark is barely reproducible against itself**:

| what changed | per-task score correlation |
|---|---|
| **nothing** (same config, rerun) | **r = 0.444** |
| the manager | r = 0.22 – 0.35 |
| the CUA model entirely | r = 0.35 – 0.41 |

Changing anything moves per-task scores about as much as changing nothing. Execution is so
stochastic that it drowns the manager signal.

Caveat: the noise floor rests on a *single* pair, so its own CI is wide (0 → 0.095), and it is a
run-level shift the paired bootstrap does not model. Every significance test here is therefore
anti-conservative.

## Why a stronger manager buys nothing

Opus **is** the better manager by every process metric. It just has no lever that reaches the
score.

| | Opus mgr | Qwen mgr |
|---|---|---|
| initial DAG subtasks | 3.68 | 3.45 |
| replan iterations | 7.95 | 5.66 |
| retries | **159** | **17** |
| variants spawned | **51** | **12** |
| manager calls | 1,653 | 950 |
| subtask instruction length | **601 chars** | **307 chars** |
| manager cost / run | **$125.67** | **$0.00** |

1. **The plans are the same.** 3.68 vs 3.45 subtasks. MyPCBench decompositions are obvious (one
   subtask per app / per data source), so there is no planning headroom for a stronger model to
   exploit.
2. **Supervision has no traction.** Opus does 9× the retries. On the 90 tasks where it retried or
   spawned variants, it scores 0.506 vs Qwen's 0.481 on those same tasks (+0.024, inside noise);
   on Qwen3.6 it is −0.010. The only lever a manager has is re-dispatching the *same weak CUA*,
   which fails again for the same reason. Opus correctly detects failure and can do nothing about
   it.
3. **Opus's verbosity actively backfires.** 2× longer subtask instructions pack more work into
   each subtask, so subagents exhaust their 60-step budget. This predicts the sign of the manager
   effect in both cells:

   | CUA | Opus subagents hitting 60-step cap | Qwen mgr | manager effect |
   |---|---|---|---|
   | Qwen3.5 | **36%** | 20% | Opus **−0.059** |
   | Qwen3.6 | **8%** | 14% | Opus **+0.024** |

   Opus loses exactly where it over-packs subtasks, and wins slightly where it doesn't.

## Failure modes

Classified from the judge's own per-rubric reasoning on failed rubrics (judge-errored rubrics
excluded). Percentages are share of that cell's failed rubrics; categories overlap.

| failure mode | qwen35+opus | qwen35+qwen | qwen36+opus | qwen36+qwen |
|---|---|---|---|---|
| A. never reached the app at all | 16.2% | 8.2% | 17.8% | 13.9% |
| B. terminal / tool thrash | 3.6% | 1.0% | 2.5% | 0.9% |
| C. navigation / URL flailing | 1.1% | 0.5% | 0.0% | 0.0% |
| D. ran out of steps / timed out | **24.8%** | **0.0%** | 19.8% | 13.7% |
| E. UI grounding / flailing | 6.7% | 9.4% | 4.2% | 8.4% |
| F. gave up prematurely | 0.6% | 3.1% | 1.5% | 1.6% |
| G. wrong / incomplete data | 6.7% | **13.8%** | 6.0% | 9.1% |
| H. never saved / sent the deliverable | 5.5% | 5.6% | 3.2% | 4.6% |
| unclassified | 47.6% | 65.6% | 55.5% | 55.7% |

**The two managers fail in opposite ways, and it nets out.** Opus over-scopes: its agents run out
of steps (D: 24.8% vs 0.0%) and never even reach the target app (A: 16.2% vs 8.2%). Qwen
under-scopes: its agents finish, but return shallow or wrong data (G: 13.8% vs 6.7%), flail on
the UI (E), and declare victory early (F: 3.1% vs 0.6%). One trades thoroughness-that-never-lands
for speed-that-lands-wrong. Same score.

### Worked examples

**Opus over-scopes → runs out of steps** — `situated_action-f032` (Opus 0.00, Qwen 1.00). Opus
plans 3 subtasks at 402 chars and burns 4 retries/variants. Judge: *"it successfully identified
Pam's email address in HooliMail, [but] was unable to locate the file, attach it to an email, or
send the email as requested. The terminal session was characterized by input issues…"* Qwen plans
2 subtasks and scores 1.00.

**Whole apps never touched** — `long_horizon-f062`. Judge: *"there is no evidence… that the agent
ever navigated to the HooliWork application or posted any announcement in the #random channel.
The agent's focus was primarily on HooliShop, LibreOffice, Gringotts, TableFind, HangryDash,
SpeedTax…"* The plan covered the app; the executor never got there.

**Qwen under-scopes → confident wrong data** — `aggregation-f001`. The agent builds the
spreadsheet but invents a row: judge notes the flight history shows four flights, *"yet the
agent's spreadsheet includes an extra entry 'DN-EVE001' (which appears to be an upcoming trip
mistakenly included or hallucinated as a past flight) and omits others. Furthermore, the
calculation … is internally inconsistent."*

**Shell work through a GUI terminal** — `retrieval-f035` (Opus 1.00, Qwen 0.00). Judge: the agent
*"repeatedly [tried] terminal commands, but consistently failed to execute any of them due to an
input issue (the insertion of `^M` characters)."*

### The CUA barely uses its bash tool

The `bash` tool is wired and offered (`run_cua_mypcbench.py` handles the no-GUI-action branch and
`_pending_bash_result`), but the Qwen CUA almost never calls it — only ~2% of subagent
trajectories contain a bash turn. Instead it does shell work **through the GUI**: base64-encode
the command → `pyperclip.copy` → `ctrl+v` into a terminal window → press Enter. That costs ~3
steps per shell command and is brittle (the `^M` failures above). This is model behavior, not a
port defect — upstream's own `qwen3.5-35b-a3b-cua_bash` baseline scores comparably (0.425).
Still, it is the single cheapest thing to fix: a CUA that used `bash` directly would reclaim a
large share of the step budget that failure mode D is currently eating.

## Known issues / confounds

1. **Judge quota contamination — FIXED, but read this before re-scoring.** The first untruncated
   pass silently scored 8.5–12.4% of its rubrics **0** because they returned
   `429 RESOURCE_EXHAUSTED`. The judge catches any per-rubric exception and records it as a
   failed rubric (`odysseys_eval.py:310-311`) — there is no retry — and the summary's
   `errored_tasks` counter does **not** catch it, because it counts errored *tasks*, not
   rubrics. So the run looks clean and is not.

   Cause: the four cells were scored as four **parallel** SLURM jobs at
   `NUM_WORKERS=4 × RUBRIC_CONC=3` = **48 concurrent requests against a single Gemini quota**.
   The repair ran them **sequentially in one job at 2×2 = 4 concurrent** and hit zero errors.
   Contaminated files are kept as `*.CONTAMINATED_429.json`.

   **Always verify after scoring** — the summary will not tell you:
   ```bash
   python3 -c "import json,sys;d=json.load(open(sys.argv[1]));t=d['tasks']
   print(sum(1 for x in t for r in x['rubric_results'] if 'RESOURCE_EXHAUSTED' in (r['final_reasoning'] or '')), 'errored rubrics')" \
     <run_dir>/mypcbench_odysseys_eval_untruncated.json
   ```
   To re-judge only the affected tasks, seed the output file with the clean tasks — the judge's
   resume logic keys on `run_dir` (`odysseys_eval.py:426-433`) and will skip them. That cost $22
   instead of $163.

2. **The 60-step cap was a bug — `run_macu.py` silently dropped `--max_steps` (FIXED).**
   Every run in this project was launched with `-- --max_steps 100`, and **every run silently
   used 60.** `parse_args()` forwards CUA flags given after `--`, but only onto attributes still
   `None` (`if getattr(args, attr) is None`). `--max_steps` carried `default=60`, so it was never
   `None`, the passthrough value was discarded, *and* it was stripped from `cua_args` too — so it
   reached the subprocess by neither path. `--sleep_after_execution` and
   `--post_task_wait_seconds` had the same defect. This is why the `*_s100` run dirs are
   misnamed: they are 60-step runs (every trajectory tops out at step 61).

   Fixed by moving those three defaults out of `add_argument()` into `_CUA_FLAG_DEFAULTS` and
   applying them *after* the forwarding loop, giving
   `explicit main arg > "--" passthrough > default`. A second cap sat behind it: a hard 30-min
   per-task wall clock in `run_cua_mypcbench.py` that could not be reached via `--` at all (the
   orchestrator builds subprocess argv explicitly, `utils/macu_runtime.py:264-275`). At ~23s per
   Qwen3.5 GUI step, 1800s silently truncates anything budgeted past ~75 steps; it is now
   `$MYPCBENCH_TASK_TIME_LIMIT` (default unchanged).

   Both fixes verified in the real 100-step runs: **max `step_num` = 100 (was 61), median 97
   (qwen35) / 73 (qwen36), 0 wall-clock cutoffs (was 39).**

   *Lesson for reading this file:* the 60-step single-agent rows are an artifact of this bug, not
   a design choice. The published MyPCBench baselines are 100-step.

3. **Step-budget confound in multi-vs-single.** Each subagent gets its own 60 steps and there are
   3.7–5.9 subagents per task, so a multi-agent cell commands ~4–6× the total step budget of a
   single-agent cell. The single agent hits its 60-step cap on **60%** of tasks (Qwen3.5) vs
   8–36% for subagents. Part of the architecture gain is bought with steps, not decomposition.

4. **Judge truncation.** `evals/odysseys_eval.py` defaults to `--max-steps 100`, keeping only
   rows with `step_num <= 100` — the judge sees the **first** 100 steps, never the end, where the
   deliverable is. Upstream never passes the flag, so 100 is canonical, and it is a no-op for the
   100-step single-agent baselines it was designed around. But a MACU *merged* trajectory is
   60 steps × N subagents (mean 113–130, max 837), so **40–55% of multi-agent tasks are judged on
   a partial trajectory** — and the more a manager decomposes, the more it is penalized.
   Reproduce the untruncated column with `MAX_STEPS=0` + `OUT_NAME=…` in `score_odysseys.sbatch`.
   Reverse caveat: untruncated scoring gives multi-agent 2–5× more effective trajectory than the
   single-agent runs it is compared against, so it is not automatically the "fairer" number.
   Neither column is confound-free.

5. **`mypcbench_184_single_qwen36` (0.249) is a broken run, not a low score.** Its agents die at a
   median of 19 steps (max 35 across all 184 tasks) — a wall-clock timeout with the slow dense
   model. Superseded by `mypcbench_184_single_qwen36_s100` (median 53, max 61). Do not quote
   0.249.

6. Stray directories (`_timedout_backup`, `aggregation-f020_pollutedbak_*`) exist in some run
   dirs. Harmless — the judge scores from the 184-task source list and reported exactly 184 tasks
   for every cell.

7. Subgroup splits (e.g. "tasks Opus left alone") sit inside the noise band and are selection-
   biased by the manager's own behavior. Not interpretable; do not quote them.

8. **A depleted Gemini balance fails exactly like a rate limit — silently, as all-zeros.** The
   first attempt to score the 100-step qwen36 baseline returned
   `429 RESOURCE_EXHAUSTED … "Your prepayment credits are depleted"` on **all 1191 rubrics**. The
   SLURM job exited `COMPLETED` and the summary reported `errored_tasks: 0`, because of the same
   catch-and-score-0 path as issue 1 — so the run presents as a legitimate **0.000**. Lowering
   concurrency does not help; this one is billing, not quota.

   The file is quarantined as `*.CREDITS_DEPLETED.json` rather than deleted, because leaving it
   in place is **actively destructive**: the judge's resume logic keeps any task with non-empty
   `rubric_scores` and no `error` key, and these had all 1191 scores populated with zeros — a
   resume would skip all 184 tasks and freeze the zeros in permanently. Verify every scoring run
   with the snippet in issue 1 before believing a number, and check the *reasoning strings*, not
   `errored_tasks`.

9. **Bash-only steps are not recorded in `traj.jsonl`.** When the agent returns no GUI action,
   `run_cua_mypcbench.py:304-331` re-predicts and `continue`s **without writing a trajectory
   row** (the path exists so a bash tool call can stage its result for the next turn). Normally
   invisible — the CUA drives shell commands through a GUI terminal, which does produce actions.
   But `long_horizon-f049` (qwen35, 100-step) degenerated into emitting
   `pyautogui.click(on='https://localhost:3001')` *inside* a `<function=bash>` block for 99
   straight steps, so it ran to completion and wrote **zero rows**. It scores 0, which is
   substantively right — the agent never took a valid action — but the empty trajectory
   overstates the case, and a task that used bash productively would be under-credited. 1/184
   tasks, reproduced identically on both attempts (deterministic, not transient).

10. **A 100-step run does not fit the judge's 100-step window.** The merged `final_traj` is
    1-indexed and carries a trailing row, so a `--max-steps 100` agent run reaches `step_num`
    **101** — on 82/184 (Qwen3.5) and 26/184 (Qwen3.6) tasks. The judge keeps rows with
    `step_num <= max_steps` (`odysseys_eval.py:180`), so its *default* would silently drop the
    **final row**: the closing action and the `DONE` response, i.e. exactly where the deliverable
    is. The 100-step baselines are therefore scored with `--max-steps 0` (unlimited). Anyone
    re-scoring them with the default will get a quietly-deflated number.

## Recommended next steps

1. ~~**Re-run single-agent at the actual 100 steps**~~ — **done and scored** (184/184 tasks,
   1191/1191 rubrics, 0 judge errors per cell). Result: the step-budget confound does **not**
   explain MACU's advantage — Qwen3.5 gains nothing from 60→100 steps. MACU's win is robust for
   Qwen3.5 and **not robust for Qwen3.6**. See the headline tables.
2. **Add a third CUA.** The one finding with real leverage — "the stronger the CUA, the less the
   manager buys" — rests on two models. A third (ideally a stronger one) would either confirm
   that MACU's value shrinks toward zero as the base agent improves, or kill the trend.
3. **Give MACU and single-agent equal *total* step budgets.** MACU still commands 60 × N steps
   against the single agent's 100. What is now ruled out is that the single agent was losing for
   lack of room to work — but an iso-compute comparison is still the cleaner experiment.
4. **A second same-config repeat** would turn the single-pair noise floor into a real estimate.
   Everything in the significance table is measured against one accidental replicate.
5. **Get the CUA to use the `bash` tool.** Failure mode D (ran out of steps) is the largest single
   bucket, and the agent currently spends ~3 steps per shell command driving a GUI terminal.

## Reproducing the scores

```bash
RUNS=<wherever your run dirs live>   # e.g. runs/ , or scratch on a cluster

# Headline (untruncated). This is score_odysseys.sbatch's default: MAX_STEPS=0,
# OUT_NAME=mypcbench_odysseys_eval_untruncated.json.
# Score cells SEQUENTIALLY at low concurrency -- they share one Gemini quota, and the
# judge turns a 429 into a silently-failed rubric scored 0 (issue 1). The wrapper
# verifies this after scoring and exits non-zero if any rubric errored.
RUN_DIR=$RUNS/mypcbench_184_macu_qwen35_qwenmgr NUM_WORKERS=2 RUBRIC_CONC=2 \
  sbatch scripts/mypcbench/score_odysseys.sbatch

RUN_DIR=$RUNS/mypcbench_184_single_qwen35_100steps NUM_WORKERS=2 RUBRIC_CONC=2 \
  sbatch scripts/mypcbench/score_odysseys.sbatch

# Sensitivity: reproduce the judge's own default 100-step window (issues 4 and 10).
RUN_DIR=$RUNS/mypcbench_184_macu_qwen35_qwenmgr \
  MAX_STEPS=100 OUT_NAME=mypcbench_odysseys_eval.json \
  NUM_WORKERS=2 RUBRIC_CONC=2 \
  sbatch scripts/mypcbench/score_odysseys.sbatch
```

Judge spend: ~$137 canonical + ~$163 untruncated (first, contaminated pass) + ~$22 repair
+ ~$56 for the two 100-step baselines ($30.29 Qwen3.5 + $25.68 Qwen3.6 — untruncated scoring of
longer trajectories costs more per cell).
