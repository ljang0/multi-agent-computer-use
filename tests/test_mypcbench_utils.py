"""Unit tests for the MyPCBench <-> MACU glue (no VM, no API).

Covers the task converter, rubric normalization/loading, and the weighted
aggregation used by ``evals/mypcbench_eval.py`` to reproduce MyPCBench's
``Perfect %`` / ``Rubric %`` metrics.
"""

from pathlib import Path
import json
import sys

import pytest

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from utils.mypcbench_utils import (  # noqa: E402
    BENCHMARK_TAG,
    aggregate_mypcbench_scores,
    convert_mypcbench_tasks,
    load_mypcbench_rubrics,
    mypcbench_task_to_cua,
    normalize_rubrics,
    weighted_task_score,
)


def _sample_task():
    # Mirrors a real MyPCBench all_tasks_with_grading.json entry.
    return {
        "id": "counterfactual-f008",
        "app": "batbucks",
        "instruction": "What if I sold all my GameStop... Use LibreOffice Calc to report this.",
        "apps_involved": ["BatBucks", "LibreOffice Calc"],
        "category": "counterfactual",
        "difficulty": "medium",
        "grading": {
            "type": "llm_judge",
            "rubrics": [
                {"criterion": "Computes the cost-basis sum", "type": "llm_judge", "weight": 0.6},
                {"criterion": "Reports the new VTI position", "type": "llm_judge", "weight": 0.4},
            ],
        },
    }


def test_task_to_cua_maps_required_fields():
    cua = mypcbench_task_to_cua(_sample_task())
    assert cua["task_id"] == "counterfactual-f008"
    assert cua["confirmed_task"].startswith("What if I sold")
    assert cua["no_initial_setup"] is True
    assert cua["website"] == ""
    assert cua["benchmark"] == BENCHMARK_TAG
    # Grading + descriptive metadata carried through verbatim.
    assert cua["grading"]["rubrics"][0]["weight"] == 0.6
    assert cua["app"] == "batbucks"
    assert cua["apps_involved"] == ["BatBucks", "LibreOffice Calc"]
    assert cua["category"] == "counterfactual"


def test_task_to_cua_rejects_missing_fields():
    with pytest.raises(ValueError):
        mypcbench_task_to_cua({"id": "x", "instruction": ""})
    with pytest.raises(ValueError):
        mypcbench_task_to_cua({"instruction": "do a thing"})


def test_normalize_rubrics_accepts_criterion_and_requirement():
    grading = {
        "rubrics": [
            {"criterion": "A", "weight": 0.7},
            {"rubric_id": "R9", "requirement": "B", "weight": 0.3},
        ]
    }
    rubrics = normalize_rubrics(grading)
    assert [r["requirement"] for r in rubrics] == ["A", "B"]
    assert rubrics[0]["id"] == "R1"  # positional fallback
    assert rubrics[1]["id"] == "R9"  # explicit rubric_id preserved
    assert rubrics[0]["weight"] == 0.7


def test_normalize_rubrics_defaults_missing_weight_to_equal_share():
    rubrics = normalize_rubrics({"rubrics": [{"criterion": "A"}, {"criterion": "B"}, {"criterion": "C"}]})
    assert all(abs(r["weight"] - 1 / 3) < 1e-9 for r in rubrics)


def test_normalize_rubrics_empty():
    assert normalize_rubrics(None) == []
    assert normalize_rubrics({}) == []
    assert normalize_rubrics({"rubrics": []}) == []


def test_convert_and_load_roundtrip(tmp_path):
    src = tmp_path / "src.json"
    out = tmp_path / "out.json"
    src.write_text(json.dumps([_sample_task()]), encoding="utf-8")

    converted = convert_mypcbench_tasks(str(src), str(out))
    assert len(converted) == 1
    assert out.is_file()
    # The converted file is itself a valid rubric source.
    rubric_index = load_mypcbench_rubrics(str(out))
    assert "counterfactual-f008" in rubric_index
    meta = rubric_index["counterfactual-f008"]
    assert len(meta["rubrics"]) == 2
    assert meta["rubrics"][0]["id"] == "R1"
    assert meta["task"].startswith("What if I sold")


def test_weighted_task_score():
    rubrics = [{"id": "R1", "weight": 0.6}, {"id": "R2", "weight": 0.4}]
    assert weighted_task_score({"R1": 1, "R2": 0}, rubrics) == pytest.approx(0.6)
    assert weighted_task_score({"R1": 1, "R2": 1}, rubrics) == pytest.approx(1.0)
    assert weighted_task_score({"R1": 0, "R2": 0}, rubrics) == pytest.approx(0.0)


def test_weighted_task_score_falls_back_to_unweighted():
    rubrics = [{"id": "R1", "weight": 0.0}, {"id": "R2", "weight": 0.0}]
    assert weighted_task_score({"R1": 1, "R2": 0}, rubrics) == pytest.approx(0.5)
    assert weighted_task_score({}, rubrics) == 0.0


def test_aggregate_scores_metrics():
    results = [
        {"task_id": "t1", "rubric_scores": {"R1": 1, "R2": 1}, "weighted_score": 1.0, "perfect": True},
        {"task_id": "t2", "rubric_scores": {"R1": 1, "R2": 0}, "weighted_score": 0.6, "perfect": False},
        {"task_id": "t3", "error": "Empty trajectory", "rubric_scores": {}, "weighted_score": 0.0},
    ]
    summary, rows = aggregate_mypcbench_scores(results, runs_dir="runs/x", judge_model="gemini-3.1-flash-lite-preview")
    assert summary["tasks"] == 3
    assert summary["graded"] == 2
    assert summary["judge_errors"] == 1
    assert summary["perfect"] == 1
    # perfect_rate counts ALL tasks (1/3); avg_score counts errored as 0 ((1.0+0.6+0)/3).
    assert summary["perfect_rate"] == pytest.approx(1 / 3, abs=1e-4)
    assert summary["avg_score"] == pytest.approx((1.0 + 0.6 + 0.0) / 3, abs=1e-4)
    assert summary["avg_graded"] == pytest.approx((1.0 + 0.6) / 2, abs=1e-4)
    # Rows are sorted by task_id and flag the judge error.
    assert [r["task_id"] for r in rows] == ["t1", "t2", "t3"]
    assert rows[2]["status"] == "judge_error"
