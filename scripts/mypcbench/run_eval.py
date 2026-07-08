#!/usr/bin/env python3
"""Offline rubric-judge evaluation for a MyPCBench MACU run.

Scores each task's merged trajectory (``<run-dir>/<task_id>/final_traj/``,
produced by MACU's ``build_merged_final_traj``) with MyPCBench's own per-step
rubric judge — the same algorithm used for the published 184-task baselines.

We reuse MyPCBench's judge primitives directly (``_load_traj``,
``grade_all_steps``, ``compute_rubric_scores``) with a ``TaskInfo`` built from
the rubric spec carried in the MACU tasks file (``data/mypcbench/*.json``),
so the trajectory layout doesn't have to match the judge's native
``vm*/<task_id>/`` convention.

Writes:
- ``<run-dir>/<task_id>/result.txt``      — weighted trajectory score (0..1)
- ``<run-dir>/mypcbench_eval.json``       — full per-task grades
- ``<run-dir>/mypcbench_summary.json``    — aggregate (mirrors MyPCBench results
  format: rubric_unweighted, avg_weighted, perfect_rate, by_category)

Usage:
    python scripts/mypcbench/run_eval.py --run-dir runs/mypcbench_184_macu_qwen
    python scripts/mypcbench/run_eval.py --run-dir runs/... --model gpt-5.4-mini
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
from pathlib import Path

DEFAULT_TASKS_FILE = "data/mypcbench/mypcbench_184.json"
# MyPCBench checkout root (has tools/run_mypcbench_rubric_judge.py); set via env/CLI.
DEFAULT_HARNESS_ROOT = os.environ.get("MYPCBENCH_ROOT")

# Default rubric judge: gemini-3.1-flash-lite via the Gemini OpenAI-compatible
# endpoint. Flash-lite is cheap (~$0.10/$0.40 per Mtok in/out) and discriminates
# well; do NOT default to a pro/reasoning model — it is ~14x costlier per token.
DEFAULT_JUDGE_MODEL = "gemini-3.1-flash-lite"
DEFAULT_JUDGE_BASE_URL = "https://generativelanguage.googleapis.com/v1beta/openai/"
DEFAULT_JUDGE_API_KEY_ENV = "GEMINI_API_KEY"


def _import_judge(harness_root: str):
    """Import MyPCBench's rubric-judge primitives from its checkout."""
    tools_dir = str(Path(harness_root) / "tools")
    if tools_dir not in sys.path:
        sys.path.insert(0, tools_dir)
    import run_mypcbench_rubric_judge as judge  # type: ignore
    return judge


def load_rubric_lookup(tasks_file: Path) -> dict[str, dict]:
    """Return {task_id: {rubric, instruction, apps, category}} from the MACU tasks file."""
    tasks = json.loads(tasks_file.read_text(encoding="utf-8"))
    out: dict[str, dict] = {}
    for t in tasks:
        raw = t.get("rubrics") or (t.get("grading") or {}).get("rubrics") or []
        rubric: list[dict] = []
        for r in raw:
            if not isinstance(r, dict):
                continue
            crit = str(r.get("criterion") or "").strip()
            if not crit:
                continue
            try:
                w = float(r.get("weight")) if r.get("weight") is not None else 1.0
            except (TypeError, ValueError):
                w = 1.0
            rubric.append({"id": f"R{len(rubric) + 1}", "criterion": crit, "weight": w})
        out[t["task_id"]] = {
            "rubric": rubric,
            "instruction": t.get("confirmed_task") or "",
            "apps": t.get("apps_involved") or [],
            "category": t.get("category_v2") or t.get("category") or "uncategorized",
        }
    return out


def find_traj_dir(task_dir: Path) -> Path | None:
    """Locate the trajectory dir to judge: prefer final_traj, else any traj.jsonl."""
    ft = task_dir / "final_traj"
    if (ft / "traj.jsonl").exists():
        return ft
    cands = sorted(task_dir.rglob("traj.jsonl"))
    return cands[0].parent if cands else None


async def _eval_one(judge, client, model, task_id, info, traj_dir, max_steps_conc, sem, usage):
    TaskInfo = judge.TaskInfo
    async with sem:
        ti = TaskInfo(
            task_id=task_id,
            instruction=info["instruction"],
            apps_involved=info["apps"],
            rubric=info["rubric"],
        )
        result = {"task_id": task_id, "category": info["category"], "traj_dir": str(traj_dir)}
        if not ti.rubric:
            return {**result, "score": 0.0, "unweighted": 0.0, "error": "no rubric"}
        steps = judge._load_traj(traj_dir)
        if not steps:
            return {
                **result, "score": 0.0, "unweighted": 0.0, "error": "empty traj",
                "rubric_scores": {r["id"]: 0 for r in ti.rubric},
            }
        grades = await judge.grade_all_steps(
            client=client, model=model, task_info=ti, steps=steps,
            run_dir=traj_dir, max_concurrent=max_steps_conc, usage_tracker=usage,
        )
        per_rubric_max, weighted = judge.compute_rubric_scores(grades, ti.rubric)
        unweighted = (sum(per_rubric_max.values()) / len(per_rubric_max)
                      if per_rubric_max else 0.0)
        return {
            **result,
            "n_steps": len(steps),
            "n_rubrics": len(ti.rubric),
            "score": round(weighted, 4),
            "unweighted": round(unweighted, 4),
            "rubric_scores": per_rubric_max,
            "rubric_weights": {r["id"]: r["weight"] for r in ti.rubric},
        }


def _summarize(results: list[dict]) -> dict:
    scored = [r for r in results if "score" in r]
    n = len(scored)
    def mean(xs):
        return round(100.0 * sum(xs) / len(xs), 4) if xs else 0.0
    weighted = [r["score"] for r in scored]
    unweighted = [r.get("unweighted", 0.0) for r in scored]
    perfect = sum(1 for r in scored if r["score"] >= 1.0)
    by_cat: dict[str, dict] = {}
    for r in scored:
        c = r.get("category", "uncategorized")
        b = by_cat.setdefault(c, {"n": 0, "_w": [], "_u": [], "perfect": 0})
        b["n"] += 1
        b["_w"].append(r["score"])
        b["_u"].append(r.get("unweighted", 0.0))
        if r["score"] >= 1.0:
            b["perfect"] += 1
    for c, b in by_cat.items():
        b["avg_weighted"] = mean(b.pop("_w"))
        b["avg_unweighted"] = mean(b.pop("_u"))
    return {
        "n": n,
        "avg_weighted": mean(weighted),
        "rubric_unweighted": mean(unweighted),
        "perfect": perfect,
        "perfect_rate": round(100.0 * perfect / n, 4) if n else 0.0,
        "gt_0": sum(1 for x in weighted if x > 0),
        "by_category": by_cat,
    }


async def main_async(args) -> int:
    judge = _import_judge(args.mypcbench_root)
    from openai import AsyncOpenAI

    lookup = load_rubric_lookup(Path(args.tasks_file))
    run_dir = Path(args.run_dir)

    # Discover per-task dirs that have a trajectory to judge.
    jobs: list[tuple[str, dict, Path]] = []
    skipped: list[str] = []
    for task_id, info in lookup.items():
        task_dir = run_dir / task_id
        if not task_dir.is_dir():
            continue
        traj_dir = find_traj_dir(task_dir)
        if traj_dir is None:
            skipped.append(task_id)
            continue
        jobs.append((task_id, info, traj_dir))

    if not jobs:
        print(f"No judgeable task trajectories found under {run_dir}", file=sys.stderr)
        return 1
    print(f"Judging {len(jobs)} task(s) under {run_dir} "
          f"({len(skipped)} skipped: no trajectory)")

    api_key = os.environ.get(args.api_key_env, "")
    client = AsyncOpenAI(api_key=api_key, base_url=args.base_url or None)
    usage = judge.ApiUsageTracker() if hasattr(judge, "ApiUsageTracker") else None
    sem = asyncio.Semaphore(args.max_concurrent_runs)

    results = await asyncio.gather(*[
        _eval_one(judge, client, args.model, tid, info, tdir,
                  args.max_concurrent_steps, sem, usage)
        for tid, info, tdir in jobs
    ])

    # Per-task result.txt + collected output.
    for r in results:
        try:
            (run_dir / r["task_id"] / "result.txt").write_text(
                f"{r.get('score', 0.0)}\n", encoding="utf-8")
        except OSError as exc:
            print(f"failed to write result.txt for {r['task_id']}: {exc}", file=sys.stderr)

    (run_dir / "mypcbench_eval.json").write_text(
        json.dumps({"model": args.model, "tasks": results, "skipped": skipped},
                   indent=2, ensure_ascii=False), encoding="utf-8")
    summary = _summarize(results)
    summary["model"] = args.model
    summary["run_dir"] = str(run_dir)
    summary["skipped_no_traj"] = len(skipped)
    (run_dir / "mypcbench_summary.json").write_text(
        json.dumps(summary, indent=2, ensure_ascii=False), encoding="utf-8")

    print(json.dumps({k: summary[k] for k in
                      ("n", "avg_weighted", "rubric_unweighted", "perfect_rate")}, indent=2))
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--run-dir", required=True, help="MACU result dir with <task_id>/final_traj.")
    ap.add_argument("--tasks-file", default=DEFAULT_TASKS_FILE)
    ap.add_argument("--mypcbench-root", default=DEFAULT_HARNESS_ROOT,
                    required=DEFAULT_HARNESS_ROOT is None,
                    help="MyPCBench checkout root (or set $MYPCBENCH_ROOT).")
    ap.add_argument("--model", default=os.environ.get("JUDGE_MODEL", DEFAULT_JUDGE_MODEL),
                    help="Rubric judge model (default: gemini-3.1-flash-lite).")
    ap.add_argument("--base-url", default=os.environ.get("JUDGE_BASE_URL", DEFAULT_JUDGE_BASE_URL),
                    help="OpenAI-compatible judge endpoint (default: Gemini).")
    ap.add_argument("--api-key-env", default=os.environ.get("JUDGE_API_KEY_ENV", DEFAULT_JUDGE_API_KEY_ENV),
                    help="Env var holding the judge API key (default: GEMINI_API_KEY).")
    ap.add_argument("--max-concurrent-runs", type=int, default=8)
    ap.add_argument("--max-concurrent-steps", type=int, default=8)
    args = ap.parse_args()
    return asyncio.run(main_async(args))


if __name__ == "__main__":
    raise SystemExit(main())
