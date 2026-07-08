#!/usr/bin/env python3
"""Build the MACU input task file for MyPCBench's canonical 184-task set.

MyPCBench's published baselines (``MyPCBench-results/<agent>/scores.json``) all
report on the same curated 184-task evaluation set. This script materializes
that set as a MACU CUA tasks JSON list so it can be fed to ``run_macu.py``.

Sources (read-only):
- ``mypcbench_184_full.json`` — the canonical 184 task definitions, each with
  ``id``, ``instruction`` and ``grading`` (``{type: llm_judge, rubrics: [...]}``).
  This is the source of truth for the instruction + rubric grading spec.
- ``scores.json`` — a published baseline; supplies ``category_v2`` (the eval
  category used for by-category reporting) and pins the exact 184 ids/order.

Each emitted task carries the MyPCBench marker fields MACU's runtime branches on
(``mypcbench: true``, ``no_initial_setup: true`` since the persona is pre-seeded
in the qcow2) plus the rubric ``grading`` spec the offline judge consumes.

Usage:
    python scripts/mypcbench/build_tasks.py
    python scripts/mypcbench/build_tasks.py --output data/mypcbench/mypcbench_184.json
"""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path

# Default locations on this host. Override via CLI flags for other checkouts.
# Source paths supplied via env or CLI (no hardcoded personal paths):
#   $MYPCBENCH_FULL_TASKS = tasks/final/mypcbench_184_full.json in a MyPCBench checkout
#   $MYPCBENCH_SCORES     = a baseline scores.json defining the canonical 184 ids
DEFAULT_FULL_TASKS = os.environ.get("MYPCBENCH_FULL_TASKS")
DEFAULT_SCORES = os.environ.get("MYPCBENCH_SCORES")
DEFAULT_OUTPUT = "data/mypcbench/mypcbench_184.json"
# Companion task-source for the canonical Odysseys full-trajectory-per-rubric
# judge (evals/odysseys_eval.py), which expects rubrics as a dict keyed by id.
DEFAULT_ODYSSEYS_OUTPUT = "data/mypcbench/mypcbench_184_odysseys.json"


def to_odysseys_tasks(tasks: list[dict]) -> list[dict]:
    """Reshape the MACU tasks into the schema evaluated by evals/odysseys_eval.py.

    That judge reads ``item['rubrics']`` as ``{id: {requirement, verification}}``
    (one call per rubric over the whole trajectory), so we key the criterion list
    by ``R1..Rn`` and map ``criterion -> requirement``.
    """
    out: list[dict] = []
    for t in tasks:
        rub: dict[str, dict] = {}
        for r in t.get("rubrics") or []:
            if not isinstance(r, dict):
                continue
            crit = str(r.get("criterion") or "").strip()
            if not crit:
                continue
            rid = f"R{len(rub) + 1}"
            rub[rid] = {
                "requirement": crit,
                "verification": "",
                "weight": r.get("weight", 1.0),
            }
        out.append(
            {
                "task_id": t["task_id"],
                "confirmed_task": t.get("confirmed_task") or "",
                "level": t.get("category_v2") or t.get("category") or "unknown",
                "rubrics": rub,
            }
        )
    return out


def _load_full_tasks(path: Path) -> dict[str, dict]:
    """Return {task_id: task_def} from the canonical 184 task file."""
    data = json.loads(path.read_text(encoding="utf-8"))
    items = data if isinstance(data, list) else list(data.values())
    by_id: dict[str, dict] = {}
    for it in items:
        if not isinstance(it, dict):
            continue
        tid = it.get("id") or it.get("task_id")
        if tid:
            by_id[tid] = it
    return by_id


def _load_scores_order(path: Path) -> list[dict]:
    """Return the 184 score rows (task_id + category_v2 + apps_involved), in order."""
    data = json.loads(path.read_text(encoding="utf-8"))
    rows = data.get("tasks") if isinstance(data, dict) else data
    if not isinstance(rows, list):
        raise ValueError(f"Unexpected scores.json shape in {path}")
    return rows


def build(full_tasks_path: Path, scores_path: Path) -> list[dict]:
    by_id = _load_full_tasks(full_tasks_path)
    rows = _load_scores_order(scores_path)

    tasks: list[dict] = []
    missing: list[str] = []
    no_rubrics: list[str] = []
    for row in rows:
        if not isinstance(row, dict):
            raise SystemExit(f"scores.json 'tasks' contains a non-dict row: {row!r}")
        tid = row.get("task_id") or row.get("id")
        if not tid:
            raise SystemExit(f"scores.json row is missing a task_id/id: {row!r}")
        full = by_id.get(tid)
        if full is None or not full.get("instruction"):
            missing.append(tid)
            continue
        grading = full.get("grading") or {}
        rubrics = grading.get("rubrics") or []
        if not rubrics:
            no_rubrics.append(tid)
        tasks.append(
            {
                "task_id": tid,
                # MACU treats this as the task instruction.
                "confirmed_task": full["instruction"],
                "website": "",
                "no_initial_setup": True,
                # MyPCBench routing marker — MACU branches on this.
                "mypcbench": True,
                # Carried metadata for the runner + offline rubric judge.
                "app": full.get("app"),
                "apps_involved": full.get("apps_involved") or row.get("apps_involved"),
                "category": full.get("category"),
                "category_v2": row.get("category_v2"),
                "difficulty": full.get("difficulty"),
                "grading": grading,
                "rubrics": rubrics,
            }
        )

    if missing:
        raise SystemExit(
            f"{len(missing)} of {len(rows)} task ids had no instruction in "
            f"{full_tasks_path}: {missing[:10]}..."
        )
    if no_rubrics:
        raise SystemExit(
            f"{len(no_rubrics)} of {len(rows)} tasks had no grading.rubrics "
            f"(needed by the offline judge): {no_rubrics[:10]}..."
        )
    if len(tasks) != len(rows):
        raise SystemExit(
            f"Emitted {len(tasks)} tasks but scores.json had {len(rows)} rows."
        )
    return tasks


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--full-tasks", default=DEFAULT_FULL_TASKS,
                    required=DEFAULT_FULL_TASKS is None,
                    help="MyPCBench full task set (or set $MYPCBENCH_FULL_TASKS).")
    ap.add_argument("--scores", default=DEFAULT_SCORES,
                    required=DEFAULT_SCORES is None,
                    help="Baseline scores.json defining the 184 ids (or $MYPCBENCH_SCORES).")
    ap.add_argument("--output", default=DEFAULT_OUTPUT)
    ap.add_argument("--odysseys-output", default=DEFAULT_ODYSSEYS_OUTPUT,
                    help="Companion task-source for the canonical odysseys judge.")
    args = ap.parse_args()

    tasks = build(Path(args.full_tasks), Path(args.scores))
    out = Path(args.output)
    out.parent.mkdir(parents=True, exist_ok=True)
    with open(out, "w", encoding="utf-8") as f:
        json.dump(tasks, f, indent=2, ensure_ascii=False)
        f.write("\n")

    n_rubrics = sum(len(t["rubrics"]) for t in tasks)
    print(f"Wrote {len(tasks)} tasks ({n_rubrics} rubric criteria) to {out}")

    odys = Path(args.odysseys_output)
    odys.parent.mkdir(parents=True, exist_ok=True)
    with open(odys, "w", encoding="utf-8") as f:
        json.dump(to_odysseys_tasks(tasks), f, indent=2, ensure_ascii=False)
        f.write("\n")
    print(f"Wrote odysseys task-source to {odys}")


if __name__ == "__main__":
    main()
