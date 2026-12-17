"""Run an allocation SLO test against the live auction cluster."""
import argparse
import csv
import json
import math
import shutil
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.request import Request, urlopen

import run_experiment as runner
import yaml
# SLO = Service Level Objective
ROOT = Path(__file__).resolve().parent
DEFAULT_CONFIG = ROOT / "configs" / "load-tests" / "throughput-five-identical.yaml"
COHORT_SIZE = 100
SLO_WINDOW_S = 300
SLO_REQUIRED = 95
OPEN_STATES = {"pending", "in_auction"}


def ramp_offsets(task_count: int, start_rate: float, end_rate: float) -> list[float]:
    """Spread tasks over a linearly increasing arrival rate, with rates in tasks/second."""
    if task_count < 1:
        raise ValueError("the throughput run needs at least one task")
    if start_rate <= 0 or end_rate < start_rate:
        raise ValueError("ramp rates must be positive and end_rate must be at least start_rate")
    if task_count == 1:
        return [0.0]

    duration = 2 * task_count / (start_rate + end_rate)
    slope = (end_rate - start_rate) / duration
    offsets = [0.0]
    for index in range(1, task_count):
        target_volume = index * task_count / (task_count - 1)
        if slope == 0:
            offset = target_volume / start_rate
        else:
            offset = 2 * target_volume / (start_rate + math.sqrt(start_rate**2 + 2 * slope * target_volume))
        offsets.append(offset)
    offsets[-1] = duration
    return offsets


def scale_trace_budgets(trace: dict, multiplier: float) -> dict:
    """Return a trace with each task's budget raised by at least `multiplier`."""
    if (isinstance(multiplier, bool) or not isinstance(multiplier, (int, float))
            or not math.isfinite(multiplier) or multiplier < 1):
        raise ValueError("budget_multiplier must be finite and at least 1")
    return {
        **trace,
        "tasks": [
            {
                **item,
                "spec": {
                    **item["spec"],
                    "max_budget": math.ceil(item["spec"]["max_budget"] * multiplier),
                },
            }
            for item in trace["tasks"]
        ],
    }


def allocation_records(tasks: list[dict], submitted: list[dict]) -> list[dict]:
    tasks_by_id = {task["task_id"]: task for task in tasks}
    records = []
    for index, submission in enumerate(submitted):
        task = tasks_by_id.get(submission["task_id"], {})
        submitted_at_text = task.get("submitted_at", submission["submitted_at"])
        submitted_at = datetime.fromisoformat(submitted_at_text.replace("Z", "+00:00"))
        allocated_at_text = task.get("allocated_at")
        allocated_at = datetime.fromisoformat(allocated_at_text.replace("Z", "+00:00")) if allocated_at_text else None
        latency = (allocated_at - submitted_at).total_seconds() if allocated_at else None
        records.append({
            "cohort": index // COHORT_SIZE + 1,
            "task_id": submission["task_id"],
            "submitted_at": submitted_at_text,
            "allocated_at": allocated_at_text or "",
            "allocation_latency_s": round(latency, 3) if latency is not None else "",
            "allocated_within_5m": latency is not None and 0 <= latency <= SLO_WINDOW_S,
            "status": task.get("status", "missing"),
            "bidder_id": task.get("bidder_id") or "",
        })
    return records


def evaluate_slo(records: list[dict]) -> dict:
    cohorts = []
    complete_records = len(records) // COHORT_SIZE * COHORT_SIZE
    evaluated_records = records[:complete_records]
    on_time = sum(record["allocated_within_5m"] for record in evaluated_records)
    for start in range(0, complete_records, COHORT_SIZE):
        cohort_records = records[start:start + COHORT_SIZE]
        cohort_on_time = sum(record["allocated_within_5m"] for record in cohort_records)
        first = datetime.fromisoformat(cohort_records[0]["submitted_at"].replace("Z", "+00:00"))
        last = datetime.fromisoformat(cohort_records[-1]["submitted_at"].replace("Z", "+00:00"))
        duration = (last - first).total_seconds()
        cohorts.append({
            "cohort": start // COHORT_SIZE + 1,
            "submitted_tasks": len(cohort_records),
            "on_time_tasks": cohort_on_time,
            "submission_rate_tasks_per_second": round((len(cohort_records) - 1) / duration, 3)
            if duration > 0 else None,
            "passed": len(cohort_records) == COHORT_SIZE and cohort_on_time >= SLO_REQUIRED,
        })
    return {
        "cohort_size": COHORT_SIZE,
        "window_s": SLO_WINDOW_S,
        "required_on_time": SLO_REQUIRED,
        "submitted_tasks": len(records),
        "evaluated_tasks": complete_records,
        "allocated_tasks": sum(bool(record["allocated_at"]) for record in evaluated_records),
        "on_time_tasks": on_time,
        "fraction_within_window": on_time / complete_records if complete_records else 0.0,
        "unevaluated_tasks": len(records) - complete_records,
        "cohorts_passed": sum(cohort["passed"] for cohort in cohorts),
        "cohort_count": len(cohorts),
        "cohorts": cohorts,
        "passed": bool(cohorts) and len(records) == complete_records
        and all(cohort["passed"] for cohort in cohorts),
    }


def ready_cohort_count(submitted: list[dict], now: datetime | None = None) -> int:
    now = now or datetime.now(timezone.utc)
    ready = 0
    for end in range(COHORT_SIZE, len(submitted) + 1, COHORT_SIZE):
        last_submitted = datetime.fromisoformat(submitted[end - 1]["submitted_at"].replace("Z", "+00:00"))
        if last_submitted + timedelta(seconds=SLO_WINDOW_S) > now:
            break
        ready += 1
    return ready


def observed_submission_rate(submitted: list[dict]) -> float | None:
    sample = submitted[-COHORT_SIZE:]
    if len(sample) < 2:
        return None
    first = datetime.fromisoformat(sample[0]["submitted_at"].replace("Z", "+00:00"))
    last = datetime.fromisoformat(sample[-1]["submitted_at"].replace("Z", "+00:00"))
    duration = (last - first).total_seconds()
    return round((len(sample) - 1) / duration, 3) if duration > 0 else None


def check_for_breach(submitted: list[dict], already_checked: int,
                     now: datetime | None = None) -> tuple[int, dict | None]:
    ready = ready_cohort_count(submitted, now)
    if ready <= already_checked:
        return already_checked, None

    tasks = runner.operator("/operator/tasks")
    checked = submitted[:ready * COHORT_SIZE]
    cohorts = evaluate_slo(allocation_records(tasks, checked))["cohorts"]
    breach = next((cohort for cohort in cohorts if not cohort["passed"]), None)
    return ready, breach


def write_results(out: Path, tasks: list[dict], auctions: list[dict], submitted: list[dict],
                  run_details: dict) -> dict:
    records = allocation_records(tasks, submitted)
    with (out / "allocation_slo.csv").open("w", newline="") as output:
        fields = ["cohort", "task_id", "submitted_at", "allocated_at", "allocation_latency_s",
                  "allocated_within_5m", "status", "bidder_id"]
        writer = csv.DictWriter(output, fieldnames=fields)
        writer.writeheader()
        writer.writerows(records)

    (out / "tasks.json").write_text(json.dumps(tasks, indent=1))
    (out / "auctions.json").write_text(json.dumps(auctions, indent=1))
    (out / "submitted.json").write_text(json.dumps(submitted, indent=1))
    metrics = {"run": run_details, "allocation_slo": evaluate_slo(records)}
    (out / "metrics.json").write_text(json.dumps(metrics, indent=1))
    return metrics


def submit_task(spec: dict) -> dict:
    request = Request(
        f"{runner.HOUSE_URL}/tasks",
        data=json.dumps(spec).encode(),
        method="POST",
        headers={"Content-Type": "application/json", "X-API-Key": "sub-key"},
    )
    with urlopen(request, timeout=30) as response:
        return json.load(response)


def wait_for_settlement(expected: int, timeout_s: float) -> tuple[list[dict], bool]:
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        tasks = runner.operator("/operator/tasks")
        if len(tasks) == expected and not any(task["status"] in OPEN_STATES for task in tasks):
            return tasks, True
        time.sleep(2)
    tasks = runner.operator("/operator/tasks")
    still_open = sum(task["status"] in OPEN_STATES for task in tasks)
    if len(tasks) != expected:
        print(f"warning: expected {expected} tasks in the house, found {len(tasks)}")
    if still_open:
        print(f"allocation observation window ended with {still_open} tasks still pending or in an auction")
    return tasks, False


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", type=Path, default=DEFAULT_CONFIG)
    parser.add_argument("--seed", type=int, default=1)
    parser.add_argument("--keep-bidders", action="store_true", help="Leave the five bidder deployments running")
    parser.add_argument("--overwrite", action="store_true", help="Overwrite this seed's previous output directory")
    args = parser.parse_args()

    experiment = yaml.safe_load(args.config.read_text())
    task_count = experiment["trace"]["tasks"]
    if task_count < COHORT_SIZE or task_count % COHORT_SIZE:
        parser.error(f"the allocation SLO test requires a positive multiple of {COHORT_SIZE} tasks")
    bidders = experiment.get("bidders", [])
    if len(bidders) != 4 or len({bidder["name"] for bidder in bidders}) != 4:
        parser.error("the throughput test requires five uniquely named bidders")
    bidder_profiles = {
        (bidder["config"], tuple(bidder.get("args", [])), bidder.get("tick_seconds", 5))
        for bidder in bidders
    }
    if len(bidder_profiles) != 1:
        parser.error("all five bidders must use the same config, arguments, and tick interval")
    load = experiment["load"]
    if load.get("pattern", "linear-ramp") != "linear-ramp":
        parser.error(f"unsupported load pattern: {load['pattern']!r}")
    offsets = ramp_offsets(task_count, load["start_tasks_per_second"], load["end_tasks_per_second"])
    out = ROOT / "results" / experiment["name"] / f"seed-{args.seed}"
    if out.exists() and any(out.iterdir()) and not args.overwrite:
        parser.error(f"{out} already contains results; choose another --seed or pass --overwrite")
    out.mkdir(parents=True, exist_ok=True)
    shutil.copy(args.config, out / "experiment.yaml")

    (ROOT / "traces").mkdir(exist_ok=True)
    trace = runner.make_trace(experiment["trace"], args.seed, experiment.get("price_unit", runner.PRICE_UNIT))
    trace_data = scale_trace_budgets(
        json.loads(trace.read_text()), experiment.get("budget_multiplier", 1.0))
    (out / "trace.json").write_text(json.dumps(trace_data, indent=1))
    runner.configure_house(experiment.get("house", {}))
    pricing = runner.pricing_args(trace_data, experiment.get(
        "operational_cost_per_min", runner.OPERATIONAL_COST_PER_MIN))

    bidders_deployed = False
    try:
        runner.deploy_bidders(experiment["bidders"], out, pricing=pricing)
        bidders_deployed = True
        time.sleep(experiment.get("warmup_s", 30))

        started = time.monotonic()
        submitted = []
        checked_cohorts = 0
        breach = None
        duration = offsets[-1]
        print(f"Submitting {task_count} tasks on a {load['start_tasks_per_second']}:"
              f"{load['end_tasks_per_second']} tasks/s ramp ({duration:.1f}s)")
        for index, item in enumerate(trace_data["tasks"]):
            while offsets[index] > time.monotonic() - started:
                time.sleep(min(1, offsets[index] - (time.monotonic() - started)))
                checked_cohorts, breach = check_for_breach(submitted, checked_cohorts)
                if breach:
                    break
            if breach:
                break
            deadline = datetime.now(timezone.utc) + timedelta(seconds=item["deadline_in_s"])
            task = submit_task({**item["spec"], "deadline": deadline.isoformat()})
            submitted.append({"index": index, "task_id": task["task_id"], "submitted_at": task["submitted_at"]})
            if (index + 1) % 10 == 0 or index + 1 == task_count:
                print(f"  submitted {index + 1}/{task_count}", flush=True)
            checked_cohorts, breach = check_for_breach(submitted, checked_cohorts)
            if breach:
                break

        if breach:
            print(f"Stopping after cohort {breach['cohort']} breached the allocation SLO "
                  f"({breach['on_time_tasks']}/{COHORT_SIZE} on time)")
        actual_duration = time.monotonic() - started
        tasks, settled = wait_for_settlement(len(submitted), 300)
        auctions = runner.operator("/operator/auctions")
        metrics = write_results(out, tasks, auctions, submitted, {
            "seed": args.seed,
            "settled": settled,
            "stopped_early": breach is not None,
            "tasks_submitted": len(submitted),
            "submission_rate_at_stop_tasks_per_second": observed_submission_rate(submitted),
            "load_pattern": "linear-ramp",
            "start_tasks_per_second": load["start_tasks_per_second"],
            "end_tasks_per_second": load["end_tasks_per_second"],
            "planned_submission_duration_s": round(duration, 3),
            "actual_submission_duration_s": round(actual_duration, 3),
        })
    finally:
        if bidders_deployed and not args.keep_bidders:
            runner.sh("helm", "uninstall", "bidders", "-n", runner.NS)

    slo = metrics["allocation_slo"]
    verdict = "PASS" if slo["passed"] else "FAIL"
    print(f"{verdict}: {slo['cohorts_passed']}/{slo['cohort_count']} cohorts passed "
          f"({slo['on_time_tasks']}/{slo['evaluated_tasks']} allocated within 300 seconds)")
    failed = next((cohort for cohort in slo["cohorts"] if not cohort["passed"]), None)
    if failed:
        print(f"First breached cohort: {failed['cohort']} at "
              f"{failed['submission_rate_tasks_per_second']} tasks/second")
        if metrics["run"]["stopped_early"]:
            print(f"Observed recent submission rate at stop: "
                  f"{metrics['run']['submission_rate_at_stop_tasks_per_second']} tasks/second")
        passing_rates = [cohort["submission_rate_tasks_per_second"]
                         for cohort in slo["cohorts"]
                         if cohort["passed"] and cohort["cohort"] < failed["cohort"]
                         and cohort["submission_rate_tasks_per_second"] is not None]
        if passing_rates:
            print(f"Highest passing rate before breach: {max(passing_rates)} tasks/second")
    if slo["unevaluated_tasks"]:
        print(f"Not evaluated: {slo['unevaluated_tasks']} tasks in an incomplete cohort")
    print(f"Data: {out / 'metrics.json'} and {out / 'allocation_slo.csv'}")
    if not slo["passed"]:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
