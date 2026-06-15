#!/usr/bin/env python3
"""Offline rubric judge for MACU runs of MyPCBench.

MyPCBench's grader is a full-trajectory per-rubric LLM-as-judge (Gemini
``gemini-3.1-flash-lite-preview``) that was itself ported from Odysseys. MACU
already ships that exact judge as ``evals/odysseys_eval.py``, so this script
reuses its judging core (``evaluate_run`` / ``make_client``) and changes only two
things:

1. Rubrics come from MyPCBench's ``grading.rubrics`` (read via
   ``utils.mypcbench_utils.load_mypcbench_rubrics`` from the converted task file).
2. Aggregation is **weighted** (MyPCBench rubric weights sum to 1.0/task) and
   reports MyPCBench's two headline metrics -- ``Perfect %`` and ``Rubric %`` --
   in a ``scores.json``-compatible shape so a MACU run can be compared directly
   against a non-MACU (single-agent) MyPCBench run scored by
   ``agent-harness/judge_results.py``.

    GEMINI_API_KEY=... python evals/mypcbench_eval.py \\
        --runs-dir runs/mypcbench_macu \\
        --task-source-json data/mypcbench/mypcbench_tasks.json \\
        --num-workers 16

The default output is ``<runs-dir>/mypcbench_scores.json`` (summary + per-task
rows + full rubric detail).
"""

from __future__ import annotations

import argparse
import asyncio
import json
import math
import os
import sys
from pathlib import Path
from typing import Any, Optional

_EVALS_DIR = str(Path(__file__).resolve().parent)
if _EVALS_DIR not in sys.path:
    sys.path.insert(0, _EVALS_DIR)
_PROJECT_ROOT = str(Path(__file__).resolve().parent.parent)
if _PROJECT_ROOT not in sys.path:
    sys.path.insert(0, _PROJECT_ROOT)

# Shared judge core (same directory). Imported lazily-safe: this module pulls in
# google-genai/openai, which the project already depends on for odysseys_eval.
from odysseys_eval import (  # noqa: E402
    DEFAULT_MAX_IMAGES,
    DEFAULT_MODEL,
    PRICING_USD_PER_M_TOKENS,
    evaluate_run,
    infer_task_id,
    make_client,
)
from utils.mypcbench_utils import (  # noqa: E402
    aggregate_mypcbench_scores,
    load_mypcbench_rubrics,
    weighted_task_score,
)

try:
    from dotenv import load_dotenv
except ImportError:  # pragma: no cover
    load_dotenv = None

from tqdm import tqdm  # noqa: E402


def discover_run_dirs(runs_dir: Path, include_incomplete: bool) -> list[Path]:
    """Find MACU task run directories under *runs_dir*.

    Supports the MACU layout (``<runs-dir>/<task_id>/{final_results.json,
    final_traj/traj.jsonl}``) and a single run dir passed directly. Mirrors
    ``odysseys_eval``'s discovery + ``result.txt`` completeness gate.
    """
    if (runs_dir / "traj.jsonl").exists() or (runs_dir / "final_traj" / "traj.jsonl").exists():
        discovered = [runs_dir]
    else:
        task_dirs = [
            d
            for d in runs_dir.iterdir()
            if d.is_dir()
            and ((d / "final_traj" / "traj.jsonl").is_file() or (d / "traj.jsonl").is_file())
        ]
        discovered = sorted(task_dirs, key=str) if task_dirs else sorted(
            {p.parent for p in runs_dir.rglob("traj.jsonl")}, key=str
        )

    if include_incomplete:
        return discovered

    complete: list[Path] = []
    for run_dir in discovered:
        ok = (run_dir / "final_results.json").is_file()
        if not ok:
            try:
                first = (run_dir / "result.txt").read_text(encoding="utf-8").strip().splitlines()[0]
                ok = math.isfinite(float(first))
            except Exception:
                ok = False
        if ok:
            complete.append(run_dir)
    return complete


async def main_async(args: argparse.Namespace) -> None:
    if not args.runs_dir.exists():
        raise SystemExit(f"Runs directory not found: {args.runs_dir}")

    run_dirs = discover_run_dirs(args.runs_dir, args.include_incomplete)
    if not run_dirs:
        raise SystemExit(f"No MyPCBench run directories found in: {args.runs_dir}")
    print(f"Found {len(run_dirs)} run dir(s) in {args.runs_dir}.")

    if not args.task_source_json or not args.task_source_json.exists():
        raise SystemExit(
            "--task-source-json is required and must exist (the converted MyPCBench "
            "task file, e.g. data/mypcbench/mypcbench_tasks.json)."
        )
    rubric_index = load_mypcbench_rubrics(str(args.task_source_json))
    # evaluate_run expects task_index[task_id] = {"task": ..., "rubrics": [...]}.
    task_index = {
        tid: {"task": meta["task"], "rubrics": meta["rubrics"]}
        for tid, meta in rubric_index.items()
    }
    print(f"Loaded rubrics for {len(task_index)} task(s) from {args.task_source_json}.")

    backend, client = make_client(args)
    concurrency = min(max(1, args.num_workers), len(run_dirs))
    rubric_concurrency = max(1, args.max_concurrent_rubrics)
    print(f"Backend: {backend} ({args.model}), run_concurrency={concurrency}, rubric_concurrency={rubric_concurrency}")
    semaphore = asyncio.Semaphore(concurrency)

    async def run_one(run_dir: Path) -> dict[str, Any]:
        async with semaphore:
            result = await evaluate_run(
                run_dir,
                client,
                backend,
                args.model,
                task_index,
                args.max_images,
                args.max_steps,
                rubric_concurrency,
            )
        # Re-aggregate with MyPCBench weights.
        task_id = result.get("task_id") or infer_task_id(run_dir)
        rubrics = (task_index.get(task_id) or {}).get("rubrics", [])
        rubric_scores = result.get("rubric_scores") or {}
        result["weighted_score"] = round(weighted_task_score(rubric_scores, rubrics), 4)
        result["num_rubrics"] = len(rubrics)
        return result

    tasks = [asyncio.create_task(run_one(rd)) for rd in run_dirs]
    results: list[dict[str, Any]] = []
    with tqdm(total=len(tasks), desc="Judging", unit="task") as pbar:
        for fut in asyncio.as_completed(tasks):
            res = await fut
            results.append(res)
            pbar.set_postfix_str(f"last={res.get('task_id')}", refresh=False)
            pbar.update(1)

    summary, rows = aggregate_mypcbench_scores(
        results, runs_dir=str(args.runs_dir), judge_model=args.model
    )
    total_input = summary["total_input_tokens"]
    total_output = summary["total_output_tokens"]

    output_path = args.output or (args.runs_dir / "mypcbench_scores.json")
    output_path.parent.mkdir(parents=True, exist_ok=True)
    with open(output_path, "w", encoding="utf-8") as f:
        json.dump({"summary": summary, "rows": rows, "tasks": results}, f, indent=2, ensure_ascii=False)

    print(f"\nResults written to: {output_path}")
    print(
        f"Perfect %: {summary['perfect_rate'] * 100:.1f}  "
        f"(  {summary['perfect']}/{summary['tasks']} task(s))"
    )
    print(f"Rubric  %: {summary['avg_score'] * 100:.1f}  (weighted mean over all tasks)")
    if summary["judge_errors"]:
        print(f"Judge errors: {summary['judge_errors']} task(s) (counted as 0).")
    if args.model.lower() in PRICING_USD_PER_M_TOKENS:
        print(f"Judge cost: ${summary['total_cost_usd']:.4f} ({total_input} in + {total_output} out tokens)")


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--runs-dir", type=Path, required=True, help="MACU result root (a dir of <task_id>/ run dirs).")
    parser.add_argument(
        "--task-source-json",
        type=Path,
        required=True,
        help="Converted MyPCBench task file with grading.rubrics (from scripts/convert_mypcbench_tasks.py).",
    )
    parser.add_argument("--output", type=Path, default=None, help="Output JSON (default: <runs-dir>/mypcbench_scores.json).")
    parser.add_argument("--model", default=DEFAULT_MODEL, help=f"Judge model (default: {DEFAULT_MODEL}).")
    parser.add_argument("--api-key", default=None)
    parser.add_argument("--api-base", default=None)
    parser.add_argument("--gemini-api-key", default=None)
    parser.add_argument("--env-file", type=Path, default=None)
    parser.add_argument("--max-images", type=int, default=DEFAULT_MAX_IMAGES, help="Keep the last N screenshots per trajectory; 0 = unlimited.")
    parser.add_argument("--max-steps", type=int, default=0, help="Only consider rows with step_num <= this; 0 = unlimited.")
    parser.add_argument("--num-workers", type=int, default=8, help="Max concurrent tasks.")
    parser.add_argument("--max-concurrent-rubrics", type=int, default=4, help="Max concurrent rubric calls per task.")
    parser.add_argument("--include-incomplete", action="store_true", default=False)
    args = parser.parse_args()

    env_path = args.env_file if args.env_file is not None else Path(".env")
    if env_path.is_file():
        if load_dotenv is None:
            raise SystemExit(f"Found {env_path} but python-dotenv is not installed (`pip install python-dotenv`).")
        load_dotenv(dotenv_path=env_path, override=False)
    elif args.env_file is not None:
        raise SystemExit(f"--env-file path does not exist: {env_path}")

    if args.api_key is None:
        args.api_key = os.getenv("OPENAI_API_KEY")
    if args.gemini_api_key is None:
        args.gemini_api_key = os.getenv("GEMINI_API_KEY") or os.getenv("GOOGLE_API_KEY")
    return args


def main() -> None:
    asyncio.run(main_async(parse_args()))


if __name__ == "__main__":
    main()
