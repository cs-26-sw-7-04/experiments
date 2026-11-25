"""Turn one or more experiment result directories into welfare metrics.

    make analyze RESULTS="results/truthful-baseline/seed-1 results/markup-bidders/seed-1"

Reads what run_experiment.py saved (the house's auctions.json and tasks.json, each bidder's BIDLOG events and, if
exported, bids.json) and writes metrics.json next to them. Prints comparison tables. See WELFARE_METRICS.md.

Welfare is task value less the winners' true cost, summed over awards. It is counted at several levels, each computed
from the bundles the bidders logged with their true costs (see counterfactual.py):
  optimum            the best the logged bundles allow over the whole run, every task counted once. The upper bound.
  truthful_comb      the auctions cleared again with the combinatorial solver, everyone asking their true cost
  truthful           the same with the run's own mechanism: the welfare if every bidder had bid truthfully
  achieved           the house's actual awards at the winners' true cost
  realised           achieved, with the cost actually incurred against the measured surplus for jobs that finished
The gaps between them are the losses, which add up to optimum - realised:
  fragmentation = optimum - truthful_comb      selling tasks in separate auctions and rounds
  mechanism     = truthful_comb - truthful     the allocation rule (0 for the combinatorial solver)
  strategic     = truthful - achieved          bidders not asking their true cost
  forecast      = achieved - realised          forecast error on the jobs that finished

Quality of service (metrics["qos"], see QOS_METRICS.md): time to award, execution time (makespan), completion rate,
expiry rate, utilisation, fairness (Jain's index), energy per task and throughput. Time-based ones carry p50/p95/p99.
Time to award is measured on the house's clock to the closing time of the winning auction; execution times and
utilisation are in the bidders' simulated time.
"""
import argparse
import json
import math
from collections import defaultdict
from datetime import datetime
from pathlib import Path

import counterfactual as cf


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


def ratio(a: float, b: float) -> float | None:
    return a / b if b else None


def sim(text: str) -> datetime:
    """A bidder's simulated time, as its log writes it."""
    return cf.parse_time(text.replace(" ", "T", 1))


def qos(tasks: list[dict], auctions: list[dict], events: dict[str, list[dict]]) -> dict:
    closes = {a["auction_id"]: cf.parse_time(a["closes_at"]) for a in auctions}
    awarded = [t for t in tasks if t["bidder_id"] and t["auction_id"] in closes]
    to_award = [(closes[t["auction_id"]] - cf.parse_time(t["submitted_at"])).total_seconds() for t in awarded]

    awards = [e for evs in events.values() for e in evs if e["event"] == "award"]
    finishes = [e for evs in events.values() for e in evs if e["event"] == "finish"]
    makespan = [(sim(e["sim_finish"]) - sim(e["sim_start"])).total_seconds() for e in awards]

    # Utilisation: each bidder's promised busy time over the simulated span in which it was bidding. Per bidder,
    # because bidders replay different dates.
    utilisation = {}
    for name, evs in events.items():
        times = [sim(e["sim_time"]) for e in evs if e["event"] == "bid"]
        jobs = [(sim(e["sim_start"]), sim(e["sim_finish"])) for e in evs if e["event"] == "award"]
        span = (max([f for _, f in jobs] + times) - min(times)).total_seconds() if times else 0
        busy = sum((f - s).total_seconds() for s, f in jobs)
        utilisation[name] = min(1.0, busy / span) if span > 0 else 0.0

    wins = [sum(len(e["tasks"]) for e in evs if e["event"] == "award") for evs in events.values()]
    wall = (max(closes[t["auction_id"]] for t in awarded) - min(cf.parse_time(t["submitted_at"]) for t in tasks)).total_seconds() \
        if awarded else 0
    n = len(tasks)
    finished_tasks = sum(len(e["tasks"]) for e in finishes)
    energy = sum(e["energy_kwh"] for e in finishes)
    grid = sum(e["grid_kwh"] for e in finishes)
    return {
        "time_to_award_s": percentiles(to_award),
        "makespan_s": percentiles(makespan),
        "completion_rate": finished_tasks / max(1, sum(len(e["tasks"]) for e in awards)),
        "expiry_rate": sum(1 for t in tasks if t["status"] in ("expired", "unallocated")) / n if n else 0.0,
        "utilisation": utilisation,
        "fairness_wins": jain(wins),
        "energy_kwh_per_task": energy / max(1, finished_tasks),
        "grid_kwh_per_task": grid / max(1, finished_tasks),
        "green_share": 1 - grid / energy if energy > 0 else None,  # share of task energy from the sites' own surplus
        "throughput_tasks_per_min": len(awarded) / (wall / 60) if wall > 0 else None,
    }


def realised(run: cf.Run, actual: cf.Allocation) -> tuple[float, int, dict[str, float]]:
    """Forecast loss (realised less expected cost) over the awards whose jobs finished, how many finished, and the
    realised cost per bidder of those that did."""
    finished = {(bidder, frozenset(e["tasks"])): e
                for bidder, evs in run.events.items() for e in evs if e["event"] == "finish"}
    loss, count, per_bidder = 0.0, 0, defaultdict(float)
    for award in actual.awards:
        event = finished.get((award.bidder, award.tasks))
        if event is None:
            continue
        loss += event["realised_cost"] - award.true_cost
        count += 1
        per_bidder[award.bidder] += event["realised_cost"] - award.true_cost
    return loss, count, per_bidder


def analyze(directory: Path, deviations: bool = True) -> dict:
    run = cf.load_run(directory)
    tasks = json.loads((directory / "tasks.json").read_text())
    auctions = json.loads((directory / "auctions.json").read_text())
    mechanism = cf.house_mechanism(run.house)
    everyone = run.bidders

    # --- the welfare levels
    best = cf.optimum(run)
    truthful_by_solver = {
        solver: cf.replay(run, cf.Mechanism("pay-as-bid", solver, options), everyone)
        for solver, options in {cf.COMBINATORIAL.solver: cf.COMBINATORIAL.options, cf.PER_TASK.solver: (),
                                mechanism.solver: mechanism.options}.items()
    }
    truthful_comb = truthful_by_solver[cf.COMBINATORIAL.solver]
    truthful = truthful_by_solver[mechanism.solver]  # the engine does not change the allocation, only payments
    actual, unmatched = cf.achieved(run)
    forecast_loss, finished, forecast_by_bidder = realised(run, actual)

    w_opt, w_comb, w_truth, w_ach = best.welfare, truthful_comb.welfare, truthful.welfare, actual.welfare
    w_real = w_ach - forecast_loss
    total_value = sum(run.values.values())
    value = sum(a.value for a in actual.awards)
    payments = sum(a.payment for a in actual.awards)
    true_cost = sum(a.true_cost for a in actual.awards)

    # --- per bidder, and whether misreporting paid off (others' asks as recorded, only this bidder truthful)
    per_bidder: dict[str, dict] = {}
    for name in everyone:
        mine = [a for a in actual.awards if a.bidder == name]
        per_bidder[name] = {
            "awards": len(mine),
            "tasks": sum(len(a.tasks) for a in mine),
            "payment": sum(a.payment for a in mine),
            "true_cost": sum(a.true_cost for a in mine),
            "utility": actual.utility(name),
            "utility_realised": actual.utility(name) - forecast_by_bidder.get(name, 0.0),
        }
    if deviations:
        as_asked = cf.replay(run, mechanism)
        for name in everyone:
            per_bidder[name]["misreport_gain"] = as_asked.utility(name) - cf.replay(run, mechanism, [name]).utility(name)

    status = defaultdict(int)
    for t in tasks:
        status[t["status"]] += 1
    allocated = sum(1 for t in tasks if t["bidder_id"])
    declared = sum(a["outcome"]["welfare"] for a in auctions if a.get("outcome"))
    late = [a for a in actual.awards if a.late]
    trace = directory / "trace.json"
    pricing = json.loads(trace.read_text()).get("pricing", {}) if trace.exists() else {}
    return {
        "mechanism": mechanism.label,
        "price_unit": pricing.get("currency_per_unit"),  # currency per unit of every amount below (None: old trace, 1e-6)
        "tasks": len(tasks),
        "task_status": dict(status),
        "allocated": allocated,
        "allocation_rate": allocated / len(tasks) if tasks else 0.0,
        "auctions": len(auctions),
        "avg_rounds": sum(t["rounds"] for t in tasks) / len(tasks) if tasks else 0.0,
        "welfare": {
            "total_value": total_value,
            "value_allocated": value,
            "declared": declared,  # what the house's own Outcome.welfare says: values less asks
            "optimum": w_opt,
            "truthful_comb": w_comb,
            "truthful_per_task": truthful_by_solver[cf.PER_TASK.solver].welfare,
            "truthful": w_truth,
            "achieved": w_ach,
            "realised": w_real,
            "efficiency": ratio(w_ach, w_opt),
            "efficiency_truthful": ratio(w_truth, w_opt),
            "efficiency_realised": ratio(w_real, w_opt),
            "normalised": ratio(w_ach, total_value),
            "losses": {
                "fragmentation": w_opt - w_comb,
                "mechanism": w_comb - w_truth,
                "strategic": w_truth - w_ach,
                "forecast": forecast_loss,
            },
            "lost": cf.lost_value(run, actual.tasks, best.tasks),
            "late": {"awards": len(late), "tasks": sum(len(a.tasks) for a in late), "value": sum(a.value for a in late)},
            "realised_coverage": ratio(finished, len(actual.awards)),
        },
        "market": {
            "payments": payments,
            "submitter_surplus": value - payments,
            "bidder_utility": payments - true_cost,
            "overpayment_ratio": ratio(payments, true_cost),  # payments per unit of the winners' true cost
            "submitter_share": ratio(value - payments, w_ach),
            "bidder_ir_violations": sum(1 for a in actual.awards if a.payment < a.true_cost),  # paid below cost
            "bidder_ir_shortfall": sum(a.true_cost - a.payment for a in actual.awards if a.payment < a.true_cost),
            "submitter_ir_violations": sum(1 for a in actual.awards if a.payment > a.value),  # paid above value
        },
        "bidders": per_bidder,
        "checks": {
            "replay_mismatches": cf.replay_mismatches(run, mechanism),  # should be 0: the logs hold what was cleared
            "house_bid_mismatches": cf.house_bid_mismatches(run),       # should be 0 (None without bids.json)
            "unmatched_awards": len(unmatched),                          # left out of the welfare
            "unmatched_value": sum(sum(run.values[t] for t in a["task_ids"]) for a in unmatched),
            "costs_from_award_event": actual.count("award"),             # per-task sets the bidder priced again
            "costs_summed_from_singles": actual.count("singles") + truthful.count("singles"),  # approximations
        },
        "qos": qos(tasks, auctions, run.events),
    }


def fmt(value) -> str:
    if value is None:
        return "-"
    if isinstance(value, float):
        return f"{value:.3f}" if value == 0 or abs(value) >= 0.01 else f"{value:.2e}"
    return str(value)


def table(rows: dict[str, dict], columns: list[tuple[str, callable]], width: int = 16) -> str:
    first = max(len(name) for name in rows) + 2
    lines = ["".ljust(first) + "".join(c.rjust(width) for c, _ in columns)]
    for name, m in rows.items():
        lines.append(name.ljust(first) + "".join(fmt(get(m)).rjust(width) for _, get in columns))
    return "\n".join(lines)


WELFARE = [
    ("alloc_rate", lambda m: m["allocation_rate"]),
    ("optimum", lambda m: m["welfare"]["optimum"]),
    ("truthful", lambda m: m["welfare"]["truthful"]),
    ("achieved", lambda m: m["welfare"]["achieved"]),
    ("realised", lambda m: m["welfare"]["realised"]),
    ("efficiency", lambda m: m["welfare"]["efficiency"]),
    ("loss_frag", lambda m: m["welfare"]["losses"]["fragmentation"]),
    ("loss_mech", lambda m: m["welfare"]["losses"]["mechanism"]),
    ("loss_strat", lambda m: m["welfare"]["losses"]["strategic"]),
    ("loss_fcast", lambda m: m["welfare"]["losses"]["forecast"]),
    ("lost_capacity", lambda m: m["welfare"]["lost"]["value"]["capacity"]),
    ("lost_misalloc", lambda m: m["welfare"]["lost"]["value"]["misallocated"]),
]
MARKET = [
    ("payments", lambda m: m["market"]["payments"]),
    ("sub_surplus", lambda m: m["market"]["submitter_surplus"]),
    ("bid_utility", lambda m: m["market"]["bidder_utility"]),
    ("overpay", lambda m: m["market"]["overpayment_ratio"]),
    ("bidder_IR_x", lambda m: m["market"]["bidder_ir_violations"]),
    ("late_tasks", lambda m: m["welfare"]["late"]["tasks"]),
    ("unmatched", lambda m: m["checks"]["unmatched_awards"]),
    ("replay_x", lambda m: m["checks"]["replay_mismatches"]),
    ("coverage", lambda m: m["welfare"]["realised_coverage"]),
]


def p95(key):
    return lambda m: m["qos"][key]["p95"] if m["qos"][key] else None


QOS = [
    ("award_p95_s", p95("time_to_award_s")),
    ("makespan_p95_s", p95("makespan_s")),
    ("completion", lambda m: m["qos"]["completion_rate"]),
    ("expiry", lambda m: m["qos"]["expiry_rate"]),
    ("fairness", lambda m: m["qos"]["fairness_wins"]),
    ("kwh/task", lambda m: m["qos"]["energy_kwh_per_task"]),
    ("green_share", lambda m: m["qos"]["green_share"]),
    ("tasks/min", lambda m: m["qos"]["throughput_tasks_per_min"]),
]


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("results", nargs="+", type=Path)
    ap.add_argument("--no-deviations", action="store_true", help="Skip the per-bidder misreport check (one replay each)")
    args = ap.parse_args()
    rows = {}
    for directory in args.results:
        metrics = analyze(directory, not args.no_deviations)
        (directory / "metrics.json").write_text(json.dumps(metrics, indent=1))
        rows["/".join(directory.parts[-2:])] = metrics
    print("Welfare (price units)")
    print(table(rows, WELFARE))
    print("\nPayments and checks")
    print(table(rows, MARKET))
    print("\nQuality of service")
    print(table(rows, QOS))


if __name__ == "__main__":
    main()
