"""MyPCBench <-> MACU glue.

MyPCBench (https://mypcbench.com) is a personal-assistant CUA benchmark: 184
rubric-graded tasks on a seeded QEMU/KVM Ubuntu VM whose in-VM Control API is
OSWorld-compatible. MACU therefore runs it as a *generic CUA* benchmark (no
OSWorld ``domain`` -> ``is_osworld=False`` -> no in-VM evaluator), exactly like
Odysseys / Online-Mind2Web, and scores it offline with ``evals/mypcbench_eval.py``.

This module owns the two pieces of shared schema knowledge:

1. ``convert_mypcbench_tasks`` -- turn MyPCBench's ``all_tasks_with_grading.json``
   into a MACU CUA task list (``confirmed_task`` + ``no_initial_setup``), keeping
   the grading rubrics and task metadata alongside each item.
2. ``load_mypcbench_rubrics`` -- read the rubrics back out, normalized, keyed by
   task id, for the offline judge.

The conversion is intentionally lossless for metadata so the same converted file
can serve as the ``--task-source-json`` for the judge.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Optional

#: Marker stamped onto every converted task so downstream code (the CUA prep
#: hook, the judge) can recognize a MyPCBench task without re-reading the source.
BENCHMARK_TAG = "mypcbench"


def _rubric_text(rubric: dict) -> str:
    """Return a rubric's requirement text.

    MyPCBench task files use ``criterion`` in the flat eval file and
    ``requirement`` in the per-bucket ``*.rubrics.json`` sources; accept either.
    """
    for key in ("criterion", "requirement", "description", "success_criteria"):
        val = rubric.get(key)
        if isinstance(val, str) and val.strip():
            return val.strip()
    return ""


def normalize_rubrics(grading: Optional[dict]) -> list[dict]:
    """Normalize a task's ``grading.rubrics`` into ``{id, requirement, weight}``.

    Weights are passed through as-authored (MyPCBench weights sum to 1.0 per
    task); a missing weight defaults to an equal share so degenerate task files
    still score. Rubric ids fall back to ``R1``, ``R2``, ... by position.
    """
    if not isinstance(grading, dict):
        return []
    raw = grading.get("rubrics")
    if not isinstance(raw, list) or not raw:
        return []

    missing_weight = [r for r in raw if not isinstance(r.get("weight"), (int, float))]
    equal_share = 1.0 / len(raw) if raw else 0.0

    out: list[dict] = []
    for idx, rubric in enumerate(raw):
        if not isinstance(rubric, dict):
            continue
        weight = rubric.get("weight")
        if not isinstance(weight, (int, float)):
            weight = equal_share
        out.append(
            {
                "id": str(rubric.get("rubric_id") or rubric.get("id") or f"R{idx + 1}"),
                "requirement": _rubric_text(rubric),
                "weight": float(weight),
            }
        )
    # Silence the unused-variable linter while keeping the intent documented.
    _ = missing_weight
    return out


def mypcbench_task_to_cua(task: dict) -> dict:
    """Map one MyPCBench task dict to a MACU CUA task dict.

    MyPCBench tasks open their own (pre-logged-in) apps from a clean desktop, so
    there is no website preset: ``no_initial_setup`` is always True. Grading and
    descriptive metadata ride along so the converted file is self-describing.
    """
    task_id = str(task.get("id") or task.get("task_id") or "").strip()
    instruction = str(task.get("instruction") or task.get("confirmed_task") or "").strip()
    if not task_id or not instruction:
        raise ValueError(f"MyPCBench task missing id/instruction: {task!r}")

    converted = {
        "task_id": task_id,
        "confirmed_task": instruction,
        "website": "",
        "no_initial_setup": True,
        "benchmark": BENCHMARK_TAG,
        "grading": task.get("grading") if isinstance(task.get("grading"), dict) else {},
    }
    # Carry descriptive metadata through verbatim (used by the judge / reports).
    for key in ("app", "apps_involved", "category", "difficulty", "persona", "horizon"):
        if key in task:
            converted[key] = task[key]
    return converted


def load_mypcbench_tasks(src_path: str) -> list[dict]:
    """Load a MyPCBench task file (a JSON list of task objects)."""
    with open(src_path, "r", encoding="utf-8") as f:
        data = json.load(f)
    if not isinstance(data, list):
        raise ValueError(
            f"MyPCBench task file must be a JSON list, got {type(data).__name__}: {src_path}"
        )
    return data


def convert_mypcbench_tasks(src_path: str, out_path: str) -> list[dict]:
    """Convert a MyPCBench task file into a MACU CUA task file.

    Returns the converted task list and writes it to ``out_path`` as indented
    JSON. The output is accepted by ``run_macu.py`` (its loader only requires a
    ``confirmed_task`` key per item) and doubles as the judge's source-of-truth
    for rubrics.
    """
    tasks = load_mypcbench_tasks(src_path)
    converted = [mypcbench_task_to_cua(t) for t in tasks]
    out = Path(out_path)
    out.parent.mkdir(parents=True, exist_ok=True)
    with open(out, "w", encoding="utf-8") as f:
        json.dump(converted, f, indent=2, ensure_ascii=False)
        f.write("\n")
    return converted


def weighted_task_score(rubric_scores: dict[str, int], rubrics: list[dict]) -> float:
    """Weighted mean of per-rubric 0/1 scores using MyPCBench rubric weights.

    Falls back to an unweighted mean when weights are absent or sum to zero. The
    rubric ids in ``rubric_scores`` must match the ``id`` of the normalized
    ``rubrics`` (both produced by this module / the shared judge).
    """
    if not rubric_scores:
        return 0.0
    weight_sum = sum(float(r.get("weight") or 0.0) for r in rubrics)
    if weight_sum <= 0:
        return sum(rubric_scores.values()) / len(rubric_scores)
    acc = 0.0
    for rubric in rubrics:
        acc += float(rubric.get("weight") or 0.0) * float(rubric_scores.get(rubric["id"], 0))
    return acc / weight_sum


def aggregate_mypcbench_scores(
    results: list[dict[str, Any]],
    runs_dir: str = "",
    judge_model: str = "",
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """Build a MyPCBench-comparable ``(summary, rows)`` from per-task judge results.

    Each result dict is expected to carry: ``task_id``, ``rubric_scores`` (id->0/1),
    ``weighted_score`` (0..1), ``perfect`` (bool), optional ``error``, and token
    fields. The headline metrics mirror MyPCBench's ``scores.json``:

      * ``perfect_rate`` -- fraction of all tasks where every rubric passed ("Perfect %")
      * ``avg_score``    -- weighted mean over ALL tasks (errored count as 0) ("Rubric %")
      * ``avg_graded``   -- weighted mean over graded tasks only
    """
    graded = [r for r in results if r.get("rubric_scores") and not r.get("error")]
    errored = [r for r in results if r.get("error")]
    perfect = [r for r in graded if r.get("perfect")]
    avg_score = sum(r.get("weighted_score", 0.0) for r in results) / len(results) if results else 0.0
    avg_graded = (
        sum(r.get("weighted_score", 0.0) for r in graded) / len(graded) if graded else None
    )
    summary = {
        "runs_dir": runs_dir,
        "tasks": len(results),
        "graded": len(graded),
        "judge_errors": len(errored),
        "perfect": len(perfect),
        "perfect_rate": round(len(perfect) / len(results), 4) if results else 0.0,
        "avg_score": round(avg_score, 4),
        "avg_graded": round(avg_graded, 4) if avg_graded is not None else None,
        "judge_model": judge_model,
        "total_input_tokens": sum(int(r.get("input_tokens", 0) or 0) for r in results),
        "total_output_tokens": sum(int(r.get("output_tokens", 0) or 0) for r in results),
        "total_cost_usd": round(sum(float(r.get("cost_usd", 0.0) or 0.0) for r in results), 6),
    }
    rows = [
        {
            "task_id": r.get("task_id"),
            "status": "judge_error" if r.get("error") else "judged",
            "score": r.get("weighted_score", 0.0),
            "perfect": bool(r.get("perfect")),
            "num_rubrics": r.get("num_rubrics", 0),
            "error": r.get("error"),
        }
        for r in sorted(results, key=lambda x: str(x.get("task_id")))
    ]
    return summary, rows


def load_mypcbench_rubrics(task_source_path: str) -> dict[str, dict[str, Any]]:
    """Map ``task_id -> {"task": <instruction>, "rubrics": [...]}`` from a source file.

    Accepts either the raw MyPCBench task file or a MACU-converted one (both are
    JSON lists carrying ``grading.rubrics``). Used by the offline judge.
    """
    out: dict[str, dict[str, Any]] = {}
    for task in load_mypcbench_tasks(task_source_path):
        if not isinstance(task, dict):
            continue
        task_id = str(task.get("id") or task.get("task_id") or "").strip()
        if not task_id:
            continue
        out[task_id] = {
            "task": str(task.get("instruction") or task.get("confirmed_task") or "").strip(),
            "rubrics": normalize_rubrics(task.get("grading")),
            "category": task.get("category"),
            "difficulty": task.get("difficulty"),
            "apps_involved": task.get("apps_involved"),
        }
    return out
