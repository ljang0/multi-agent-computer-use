# MyPCBench on MACU — handoff

Operational notes for picking this work up. `README.md` is the how-to, `RESULTS.md`
is the findings; this file is what neither of them covers — the state of the work,
how to resume something interrupted, and the traps that have already cost real runs.

## Status (2026-07-14)

Code is final. Results are not: one repair is in flight.

| | state |
| --- | --- |
| Port + scoring | done; PR open against `kohjingyu/multi-agent-computer-use` |
| 4 ablation cells, 184 tasks | scored with the untruncated judge, 1191/1191 rubrics, 0 errors |
| Single-agent baseline | **being repaired** — see below |
| Architecture effect | **overstated** until the repair lands |

**The repair.** `--max-subtask-timeout` defaulted to 3600s, *below* the CUA
subprocess's own 4800s wall clock, so the orchestrator SIGTERM'd subagents mid-task.
It hit **19% of single-agent tasks (median stop: step 67 of 100) and 0% of MACU's**.
Because the baseline is the denominator of the architecture effect, the bias runs one
way: it inflates MACU's advantage. The 70 affected tasks (35 per CUA model) are being
re-run with the fixed wrapper; their stale task dirs are parked in a
`_truncated_backup_<model>/` beside each run dir, leaving 149/184 claimed so workers
pick up only the gaps.

Remaining: re-run finishes → re-score only those 70 (below) → recompute the
architecture effect → drop the banner from `RESULTS.md` → push to the PR branch.
Then **cancel the vLLM servers**; they hold 4 GPUs each and do not exit on their own.

The manager comparison (Opus vs Qwen) is unaffected — both arms are MACU cells.

## Resuming a partial run

Workers claim a task by creating its dir under `$RESULT_DIR`, so an interrupted run
resumes by simply relaunching the same fleet: existing dirs are skipped, gaps are
claimed. To *force* a re-run of specific tasks, move their dirs out of `$RESULT_DIR`
first — do not delete them until the replacements are scored.

Replace tasks **unconditionally**, never best-of. Re-running only the tasks that
scored badly and keeping the better result biases the number upward; re-running every
task that was *mechanically* truncated, whatever it then scores, does not.

## Re-scoring a subset

The judge is resumable and keys on `run_dir`: it skips any task whose `rubric_scores`
are non-empty and which carries no `error` (`evals/odysseys_eval.py:426-433`). So to
re-judge only some tasks, drop exactly those from the existing output JSON and re-run
the scorer — the rest are skipped. On the 70-task repair this is ~$11 rather than ~$56.

Back the file up first, and abort if the number of dropped entries doesn't match the
number of tasks you meant to re-judge — a silent mismatch here corrupts the headline.

## Traps that have already cost runs

Each of these produced wrong numbers that *looked* clean. Details in `README.md`.

1. **Three timeouts stack, smallest wins.** `MYPCBENCH_TASK_TIME_LIMIT <
   --max-subtask-timeout <= --max-task-timeout`. Get it wrong and subagents are killed
   mid-task while the run still reports success — the orchestrator SIGTERMs the
   subprocess, so **nothing appears in the subprocess log**. Check the orchestrator's
   `.err`, not the subprocess `.out`. The sbatch wrapper now derives all three.
2. **A judge exception becomes a score of 0.** No retry; the summary counts errored
   *tasks*, not rubrics, so an entirely failed scoring run reports `errored_tasks: 0`
   and exits COMPLETED. A depleted API balance once zeroed all 1191 rubrics this way.
   `score_odysseys.sbatch` verifies and exits non-zero — never trust the summary.
   If a file is contaminated, **rename it** before re-scoring, or resume will happily
   skip those tasks and freeze the zeros in place.
3. **`--max-steps` truncates from the front.** The judge's own default of `100` shows
   it only the *first* 100 steps — never the end, where the deliverable is. Score at
   `MAX_STEPS=0`.
4. **Step budget is per subagent.** MACU runs N of them, so a `--max_steps` that
   matches the single agent's budget hands MACU N× the total steps. Single = 100,
   multi = 60/subagent.

## Cost

The judge re-sends every screenshot once **per rubric**, so cost scales with
(rubrics × screenshots). A 4-cell × 184-task pass is ~$120 on `gemini-3.1-flash-lite`.
Do not default to a reasoning model — `gemini-2.5-pro` runs into the hundreds.
Score cells sequentially at low concurrency (`NUM_WORKERS=2 RUBRIC_CONC=2`); they
share one quota, and a 429 is silently a zero (trap 2).

## Open threads

- **Repeat the architecture effect on the repaired baseline.** It will shrink. Expect
  it to survive on Qwen3.5 and get shakier on Qwen3.6, already the non-robust cell.
- **MACU's win is partly redundancy, not decomposition.** Gain by app count is not
  monotonic (1 app +29pp, 2 apps +40pp, 3+ apps +26pp), and single-app tasks — where
  decomposition should not help — still gain, with 4.4–7.4 subagents spawned. The
  current data cannot separate decomposition from ensembling. An ablation that gives
  the single agent N parallel attempts would.
- **Noise floor is +0.047** (CI [−0.001, +0.095]), measured from an accidental
  same-config replicate. Nothing smaller than that is a result.
