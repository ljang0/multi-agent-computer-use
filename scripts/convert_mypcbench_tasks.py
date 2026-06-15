#!/usr/bin/env python3
"""Convert a MyPCBench task file into a MACU CUA task file.

MyPCBench ships its tasks as ``tasks/final/all_tasks_with_grading.json`` (a JSON
list of rubric-graded task objects). MACU runs them as generic CUA tasks, so this
script flattens each into ``{task_id, confirmed_task, no_initial_setup, grading,
...}`` -- the shape ``run_macu.py`` loads. The output also keeps the grading
rubrics, so the same file can be passed to ``evals/mypcbench_eval.py`` as
``--task-source-json``.

    python scripts/convert_mypcbench_tasks.py \\
        ../MyPCBench/tasks/final/all_tasks_with_grading.json \\
        data/mypcbench/mypcbench_tasks.json
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

_PROJECT_ROOT = str(Path(__file__).resolve().parent.parent)
if _PROJECT_ROOT not in sys.path:
    sys.path.insert(0, _PROJECT_ROOT)

from utils.mypcbench_utils import convert_mypcbench_tasks  # noqa: E402


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "src",
        help="Path to MyPCBench tasks JSON (e.g. tasks/final/all_tasks_with_grading.json).",
    )
    parser.add_argument(
        "out",
        nargs="?",
        default="data/mypcbench/mypcbench_tasks.json",
        help="Output MACU CUA task file (default: data/mypcbench/mypcbench_tasks.json).",
    )
    args = parser.parse_args()

    converted = convert_mypcbench_tasks(args.src, args.out)
    graded = sum(1 for t in converted if t.get("grading", {}).get("rubrics"))
    print(
        f"Wrote {len(converted)} task(s) ({graded} with rubrics) to "
        f"{Path(args.out).resolve()}"
    )


if __name__ == "__main__":
    main()
