from datetime import datetime, timedelta, timezone

import pytest

from throughput_test import (
    allocation_records,
    check_for_breach,
    evaluate_slo,
    observed_submission_rate,
    ramp_offsets,
    ready_cohort_count,
    scale_trace_budgets,
    write_results,
)


def submissions_for(tasks):
    return [
        {"task_id": task["task_id"], "submitted_at": task["submitted_at"]}
        for task in tasks
    ]


def evaluate_tasks(tasks, submitted=None):
    if submitted is None:
        submitted = submissions_for(tasks)
    return evaluate_slo(allocation_records(tasks, submitted))


def test_ramp_offsets_cover_the_requested_tasks_and_accelerate():
    offsets = ramp_offsets(100, 0.5, 2.0)

    assert len(offsets) == 100
    assert offsets[0] == 0
    assert offsets[-1] == pytest.approx(80)
    assert offsets == sorted(offsets)
    assert offsets[49] > 40
    assert offsets[49] - offsets[48] > offsets[98] - offsets[97]


def test_budget_multiplier_raises_budgets_without_mutating_the_source_trace():
    trace = {"tasks": [{"spec": {"max_budget": 10}}, {"spec": {"max_budget": 11}}]}

    scaled = scale_trace_budgets(trace, 1.5)

    assert [item["spec"]["max_budget"] for item in scaled["tasks"]] == [15, 17]
    assert [item["spec"]["max_budget"] for item in trace["tasks"]] == [10, 11]


@pytest.mark.parametrize("multiplier", [0.99, float("inf"), float("nan"), True])
def test_budget_multiplier_must_be_finite_and_at_least_one(multiplier):
    with pytest.raises(ValueError, match="budget_multiplier"):
        scale_trace_budgets({"tasks": []}, multiplier)


def test_slo_passes_at_95_and_fails_at_94():
    submitted = datetime(2026, 12, 1, tzinfo=timezone.utc)
    tasks = [
        {
            "task_id": str(index),
            "submitted_at": submitted.isoformat(),
            "allocated_at": (submitted + timedelta(seconds=300 if index < 95 else 301)).isoformat(),
            "status": "executing",
            "bidder_id": "bidder",
        }
        for index in range(100)
    ]

    assert evaluate_tasks(tasks)["passed"] is True
    tasks[94]["allocated_at"] = (submitted + timedelta(seconds=301)).isoformat()
    result = evaluate_tasks(tasks)
    assert result["on_time_tasks"] == 94
    assert result["passed"] is False


def test_each_100_task_cohort_must_pass_independently():
    tasks = []
    start = datetime(2026, 12, 1, tzinfo=timezone.utc)
    for index in range(200):
        submitted = start + timedelta(seconds=index)
        on_time = index < 95 or index >= 100 and index < 195
        tasks.append({
            "task_id": f"{index:04}",
            "submitted_at": submitted.isoformat(),
            "allocated_at": (submitted + timedelta(seconds=300 if on_time else 301)).isoformat(),
            "status": "executing",
        })

    submitted = submissions_for(tasks)
    result = evaluate_tasks(tasks, submitted)

    assert observed_submission_rate(submitted) == 1
    assert result["on_time_tasks"] == 190
    assert result["cohorts_passed"] == 2
    assert result["cohort_count"] == 2
    assert [cohort["on_time_tasks"] for cohort in result["cohorts"]] == [95, 95]
    assert [cohort["submission_rate_tasks_per_second"] for cohort in result["cohorts"]] == [1, 1]
    assert result["passed"] is True

    tasks[194]["allocated_at"] = (
        datetime.fromisoformat(tasks[194]["submitted_at"]) + timedelta(seconds=301)
    ).isoformat()
    result = evaluate_tasks(tasks, submitted)
    assert result["on_time_tasks"] == 189
    assert result["cohorts_passed"] == 1
    assert result["passed"] is False


def test_incomplete_cohort_fails():
    submitted = datetime(2026, 12, 1, tzinfo=timezone.utc)
    tasks = [{
        "task_id": str(index),
        "submitted_at": submitted.isoformat(),
        "allocated_at": (submitted + timedelta(seconds=1)).isoformat(),
        "status": "executing",
    } for index in range(99)]

    result = evaluate_tasks(tasks)

    assert result["cohort_count"] == 0
    assert result["unevaluated_tasks"] == 99
    assert result["passed"] is False


def test_stops_checking_until_a_cohort_has_had_its_full_slo_window(monkeypatch):
    start = datetime(2026, 12, 1, tzinfo=timezone.utc)
    submitted = [{
        "index": index,
        "task_id": str(index),
        "submitted_at": (start + timedelta(seconds=index)).isoformat(),
    } for index in range(100)]
    tasks = [{
        "task_id": str(index),
        "submitted_at": item["submitted_at"],
        "allocated_at": (start + timedelta(seconds=index + 301)).isoformat(),
        "status": "executing",
    } for index, item in enumerate(submitted)]
    monkeypatch.setattr("throughput_test.runner.operator", lambda path: tasks)

    assert ready_cohort_count(submitted, start + timedelta(seconds=398)) == 0
    checked, breach = check_for_breach(submitted, 0, start + timedelta(seconds=399))

    assert checked == 1
    assert breach["cohort"] == 1
    assert breach["on_time_tasks"] == 0


def test_missing_result_does_not_shift_submission_cohorts():
    submitted_at = datetime(2026, 12, 1, tzinfo=timezone.utc)
    submitted = []
    tasks = []
    for index in range(200):
        task_id = f"{index:04}"
        submitted.append({
            "index": index,
            "task_id": task_id,
            "submitted_at": submitted_at.isoformat(),
        })
        if index == 99:
            continue
        tasks.append({
            "task_id": task_id,
            "submitted_at": submitted_at.isoformat(),
            "allocated_at": (
                submitted_at + timedelta(seconds=301 if 94 <= index < 99 else 1)
            ).isoformat(),
            "status": "executing",
        })

    result = evaluate_tasks(tasks, submitted)

    assert [cohort["submitted_tasks"] for cohort in result["cohorts"]] == [100, 100]
    assert [cohort["on_time_tasks"] for cohort in result["cohorts"]] == [94, 100]
    assert result["cohorts_passed"] == 1
    assert result["passed"] is False


def test_missing_allocation_time_does_not_count_as_success():
    submitted = datetime(2026, 12, 1, tzinfo=timezone.utc)
    tasks = [
        {
            "task_id": str(index),
            "submitted_at": submitted.isoformat(),
            "allocated_at": (submitted + timedelta(seconds=100)).isoformat() if index < 94 else None,
            "status": "pending",
        }
        for index in range(100)
    ]

    result = evaluate_tasks(tasks)
    assert result["allocated_tasks"] == 94
    assert result["on_time_tasks"] == 94
    assert result["passed"] is False


def test_standalone_run_writes_task_timing_csv_and_metrics(tmp_path):
    submitted = datetime(2026, 12, 1, tzinfo=timezone.utc)
    tasks = [{
        "task_id": "task-1",
        "submitted_at": submitted.isoformat(),
        "allocated_at": (submitted + timedelta(seconds=12)).isoformat(),
        "status": "executing",
        "bidder_id": "alice",
    }]

    metrics = write_results(tmp_path, tasks, [], submissions_for(tasks), {"seed": 1})

    assert metrics["allocation_slo"]["submitted_tasks"] == 1
    assert metrics["allocation_slo"]["unevaluated_tasks"] == 1
    assert (tmp_path / "metrics.json").exists()
    csv_rows = (tmp_path / "allocation_slo.csv").read_text().splitlines()
    assert csv_rows[1].endswith(",12.0,True,executing,alice")