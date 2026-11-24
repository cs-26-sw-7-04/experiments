"""Turn one or more experiment result directories into welfare metrics.

    make analyze RESULTS="results/truthful-vs-markup/seed-1 results/other/seed-1"

Reads what run_experiment.py saved (the house's auctions.json and tasks.json, and each bidder's BIDLOG events) and writes
metrics.json next to them. With several directories it also prints a comparison table.

Welfare is counted three ways, because the house only sees asks:
  declared  task values less the asks, which is what the house's own `Outcome.welfare` says
  true      task values less the winners' true expected costs (from the bidders' logs). The social welfare.
  optimum   the best true welfare the submitted bundles could have given, solved per auction on the true costs.
`efficiency` is true / optimum, so it is below 1 when bidders distort their asks or the house allocates badly.

Quality of service (metrics["qos"], see ../QOS_METRICS.md): time to award, execution time (makespan), completion rate,
expiry rate, utilisation, fairness (Jain's index), energy per task and throughput. Time-based ones carry p50/p95/p99.
Time to award is measured on the house's clock to the closing time of the winning auction; execution times and
utilisation are in the bidders' simulated time.
"""
import argparse
import json
import math
import uuid
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path

from auction_house import components, plugins  # noqa: F401 (importing components registers the solvers)
from auction_house.domain import Bid, BundleBid


def read_events(directory: Path) -> dict[str, list[dict]]:
    return {
        path.stem: [json.loads(line) for line in path.read_text().splitlines() if line.strip()]
        for path in sorted((directory / "bidders").glob("*.jsonl"))
    }


def parse_time(text: str) -> datetime:
    return datetime.fromisoformat(text.replace("Z", "+00:00"))


def percentiles(values: list[float]) -> dict | None:
    """Nearest-rank p50/p95/p99, with the mean and the count."""
    if not values:
        return None
    ordered = sorted(values)
    pick = lambda q: ordered[min(len(ordered) - 1, math.ceil(q * len(ordered)) - 1)]
    return {"n": len(ordered), "mean": sum(ordered) / len(ordered), "p50": pick(0.5), "p95": pick(0.95), "p99": pick(0.99)}


def jain(values: list[float]) -> float | None:
    """1 when everyone gets the same, 1/n when one gets everything."""
    total = sum(v * v for v in values)
    return sum(values) ** 2 / (len(values) * total) if values and total else None


def qos(tasks: list[dict], auctions: list[dict], events: dict[str, list[dict]]) -> dict:
    closes = {a["auction_id"]: parse_time(a["closes_at"]) for a in auctions}
    awarded = [t for t in tasks if t["bidder_id"] and t["auction_id"] in closes]
    to_award = [(closes[t["auction_id"]] - parse_time(t["submitted_at"])).total_seconds() for t in awarded]

    awards = [e for evs in events.values() for e in evs if e["event"] == "award"]
    finishes = [e for evs in events.values() for e in evs if e["event"] == "finish"]
    sim = lambda text: parse_time(text.replace(" ", "T", 1))
    makespan = [(sim(e["sim_finish"]) - sim(e["sim_start"])).total_seconds() for e in awards]

    # Utilisation: promised busy time of each bidder over the simulated span in which it was bidding
    times = [sim(e["sim_time"]) for evs in events.values() for e in evs if e["event"] == "bid"]
    ends = [sim(e["sim_finish"]) for e in awards]
    span = (max(ends + times) - min(times)).total_seconds() if times else 0
    busy = {name: sum((sim(e["sim_finish"]) - sim(e["sim_start"])).total_seconds() for e in evs if e["event"] == "award")
            for name, evs in events.items()}
    utilisation = {name: min(1.0, b / span) for name, b in busy.items()} if span > 0 else {}

    wins = [sum(len(e["tasks"]) for e in evs if e["event"] == "award") for evs in events.values()]
    wall = (max(closes[t["auction_id"]] for t in awarded) - min(parse_time(t["submitted_at"]) for t in tasks)).total_seconds() \
        if awarded else 0
    n = len(tasks)
    return {
        "time_to_award_s": percentiles(to_award),
        "makespan_s": percentiles(makespan),
        "completion_rate": sum(len(e["tasks"]) for e in finishes) / max(1, sum(len(e["tasks"]) for e in awards)),
        "expiry_rate": sum(1 for t in tasks if t["status"] in ("expired", "unallocated")) / n if n else 0.0,
        "utilisation": utilisation,
        "fairness_wins": jain(wins),
        "energy_kwh_per_task": sum(e["energy_kwh"] for e in finishes) / max(1, sum(len(e["tasks"]) for e in finishes)),
        "grid_kwh_per_task": sum(e["grid_kwh"] for e in finishes) / max(1, sum(len(e["tasks"]) for e in finishes)),
        "throughput_tasks_per_min": len(awarded) / (wall / 60) if wall > 0 else None,
    }


def optimum_welfare(solver, auction: dict, budgets: dict[str, int], bid_events: dict[str, dict]) -> int:
    """The best welfare for the auction's tasks if every bidder had asked its true cost."""
    values = {uuid.UUID(t): budgets[t] for t in auction["task_ids"]}
    bids = [
        Bid(auction_id=uuid.UUID(auction["auction_id"]), bidder_id=name, placed_at=datetime.now(timezone.utc), bundles=tuple(
            BundleBid(tasks=frozenset(map(uuid.UUID, b["tasks"])), price=max(0, math.ceil(b["true_cost"])))
            for b in event["bundles"]))
        for name, event in bid_events.items()
    ]
    return solver.solve(values, bids).welfare if bids else 0


def analyze(directory: Path, solver) -> dict:
    auctions = json.loads((directory / "auctions.json").read_text())
    tasks = json.loads((directory / "tasks.json").read_text())
    events = read_events(directory)
    budgets = {t["task_id"]: t["spec"]["max_budget"] for t in tasks}

    # (bidder, auction, tasks) -> what the bidder knows about its own award
    awards_logged = {
        (name, e["auction_id"], frozenset(e["tasks"])): e
        for name, evs in events.items() for e in evs if e["event"] == "award"
    }
    finished = {frozenset(e["tasks"]): e for evs in events.values() for e in evs if e["event"] == "finish"}
    bids_by_auction: dict[str, dict[str, dict]] = defaultdict(dict)
    for name, evs in events.items():
        for e in evs:
            if e["event"] == "bid":
                bids_by_auction[e["auction_id"]][name] = e

    declared = value = true_cost = payments = asks = optimum = 0
    missing_logs = 0
    per_bidder: dict[str, dict] = defaultdict(lambda: {"awards": 0, "tasks": 0, "payment": 0, "true_cost": 0.0})
    realised_cost, finished_value = 0.0, 0
    for auction in auctions:
        outcome = auction.get("outcome")
        if not outcome:
            continue
        declared += outcome["welfare"]
        optimum += optimum_welfare(solver, auction, budgets, bids_by_auction.get(auction["auction_id"], {}))
        for award in outcome["awards"]:
            tasks_won = frozenset(award["task_ids"])
            logged = awards_logged.get((award["bidder_id"], auction["auction_id"], tasks_won))
            if logged is None:
                missing_logs += 1
            cost = logged["true_cost"] if logged else 0.0
            value += sum(budgets[t] for t in tasks_won)
            true_cost += cost
            payments += award["payment"]
            asks += logged["ask"] if logged else 0
            b = per_bidder[award["bidder_id"]]
            b["awards"] += 1
            b["tasks"] += len(tasks_won)
            b["payment"] += award["payment"]
            b["true_cost"] += cost
            if tasks_won in finished:
                realised_cost += finished[tasks_won]["realised_cost"]
                finished_value += sum(budgets[t] for t in tasks_won)

    status = defaultdict(int)
    for t in tasks:
        status[t["status"]] += 1
    allocated = sum(1 for t in tasks if t["bidder_id"])
    welfare_true = value - true_cost
    for b in per_bidder.values():
        b["utility"] = b["payment"] - b["true_cost"]
    return {
        "tasks": len(tasks),
        "task_status": dict(status),
        "allocated": allocated,
        "allocation_rate": allocated / len(tasks) if tasks else 0.0,
        "auctions": len(auctions),
        "avg_rounds": sum(t["rounds"] for t in tasks) / len(tasks) if tasks else 0.0,
        "value_allocated": value,
        "welfare_declared": declared,
        "welfare_true": welfare_true,
        "welfare_realised": finished_value - realised_cost,  # only the jobs that had finished when exported
        "welfare_optimum": optimum,
        "efficiency": welfare_true / optimum if optimum > 0 else None,
        "payments": payments,
        "submitter_surplus": value - payments,
        "bidder_utility": payments - true_cost,
        "awards_without_log": missing_logs,
        "bidders": dict(per_bidder),
        "qos": qos(tasks, auctions, events),
    }


def table(rows: dict[str, dict]) -> str:
    columns = ["allocation_rate", "welfare_declared", "welfare_true", "welfare_optimum", "efficiency",
               "payments", "submitter_surplus", "bidder_utility"]
    width = max(len(name) for name in rows) + 2
    lines = ["".ljust(width) + "".join(c.rjust(18) for c in columns)]
    for name, m in rows.items():
        cells = ["-" if m[c] is None else f"{m[c]:.3f}" if isinstance(m[c], float) else str(m[c]) for c in columns]
        lines.append(name.ljust(width) + "".join(c.rjust(18) for c in cells))
    return "\n".join(lines)


def qos_table(rows: dict[str, dict]) -> str:
    def p95(m, key):
        return "-" if not m["qos"][key] else f"{m['qos'][key]['p95']:.1f}"
    def num(value):
        return "-" if value is None else f"{value:.3f}"
    columns = ["award_p95_s", "makespan_p95_s", "completion", "expiry", "fairness", "kwh/task", "tasks/min"]
    width = max(len(name) for name in rows) + 2
    lines = ["".ljust(width) + "".join(c.rjust(16) for c in columns)]
    for name, m in rows.items():
        q = m["qos"]
        cells = [p95(m, "time_to_award_s"), p95(m, "makespan_s"), num(q["completion_rate"]), num(q["expiry_rate"]),
                 num(q["fairness_wins"]), num(q["energy_kwh_per_task"]), num(q["throughput_tasks_per_min"])]
        lines.append(name.ljust(width) + "".join(c.rjust(16) for c in cells))
    return "\n".join(lines)


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("results", nargs="+", type=Path)
    ap.add_argument("--optimum-solver", default="vcg_combinatorial", help="Exact solver used for the optimum")
    args = ap.parse_args()
    solver = plugins.solvers.create(plugins.ComponentSpec(name=args.optimum_solver))
    rows = {}
    for directory in args.results:
        metrics = analyze(directory, solver)
        (directory / "metrics.json").write_text(json.dumps(metrics, indent=1))
        rows["/".join(directory.parts[-2:])] = metrics
    print(table(rows))
    print()
    print(qos_table(rows))


if __name__ == "__main__":
    main()
