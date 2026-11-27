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
  scheduling    = cost as scheduled - as bid   jobs won together queued one after another (finished jobs)
  forecast      = realised - scheduled cost    forecast error on the jobs that finished

Quality of service (metrics["qos"], see QOS_METRICS.md): time to award, execution time (makespan), completion rate,
expiry rate, utilisation, fairness (Jain's index), energy per task and throughput. Time-based ones carry p50/p95/p99.
Time to award is measured on the house's clock to the closing time of the winning auction; execution times and
utilisation are in the bidders' simulated time.
"""
import argparse
import hashlib
import json
import math
from collections import defaultdict
from datetime import datetime
from pathlib import Path

import counterfactual as cf

BIDDERS = Path(__file__).resolve().parent.parent / "Bidder-Simulation"  # the bidder configs are read from here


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


def flags(args: list[str]) -> dict[str, str]:
    """`["--config=x", "--speed", "1"]` becomes `{"config": "x", "speed": "1"}`; a later flag wins, as in argparse."""
    out, i = {}, 0
    while i < len(args):
        arg = args[i]
        if arg.startswith("--"):
            key, eq, value = arg[2:].partition("=")
            if not eq and i + 1 < len(args) and not args[i + 1].startswith("--"):
                value, i = args[i + 1], i + 1
            out[key.replace("-", "_")] = value
        i += 1
    return out


def marginal_kw(directory: Path) -> dict[str, float]:
    """Each bidder's extra power draw while running a task (max less idle power, in kW), from what was deployed:
    bidders-values.yaml holds every bidder's flags, and its --config points into Bidder-Simulation/ (the image is
    built from it). Settings in the config file come first and flags override them, as in the bidder. A bidder
    whose config cannot be read is left out."""
    import yaml
    values = directory / "bidders-values.yaml"
    if not values.exists():
        return {}
    out = {}
    for bidder in (yaml.safe_load(values.read_text()) or {}).get("bidders", []):
        given = flags(bidder.get("args", []))
        settings: dict = {}
        if "config" in given:
            path = BIDDERS / given["config"]
            if not path.exists():
                continue
            for key, value in (yaml.safe_load(path.read_text()) or {}).items():
                settings.update(value if isinstance(value, dict) else {key: value})
        settings = {k: v for k, v in settings.items() if v is not None} | given
        max_w, idle_w = float(settings.get("compute_max_power", 10)), float(settings.get("compute_idle_power", 2))
        out[bidder["name"]] = max(max_w - idle_w, 0) / 1000
    return out


def clock_offsets(events: dict[str, list[dict]], house_bids: list[dict] | None) -> dict[str, float]:
    """Seconds to add to a bidder's simulated time to get the house's clock: the median of when the house received
    each bid less the simulated time the bidder logged it at (accurate to about one bidder tick)."""
    if not house_bids:
        return {}
    placed = {(b["auction_id"], b["bidder_id"]): cf.parse_time(b["placed_at"]) for b in house_bids if b.get("placed_at")}
    out = {}
    for name, evs in events.items():
        gaps = sorted((placed[(e["auction_id"], name)] - sim(e["sim_time"])).total_seconds()
                      for e in evs if e["event"] == "bid" and (e["auction_id"], name) in placed)
        if gaps:
            out[name] = gaps[len(gaps) // 2]
    return out


def qos(tasks: list[dict], auctions: list[dict], events: dict[str, list[dict]],
        house_bids: list[dict] | None = None, kw: dict[str, float] | None = None) -> dict:
    closes = {a["auction_id"]: cf.parse_time(a["closes_at"]) for a in auctions}
    awarded = [t for t in tasks if t["bidder_id"] and t["auction_id"] in closes]
    to_award = [(closes[t["auction_id"]] - cf.parse_time(t["submitted_at"])).total_seconds() for t in awarded]

    awards = [e for evs in events.values() for e in evs if e["event"] == "award"]
    finishes = [e for evs in events.values() for e in evs if e["event"] == "finish"]
    makespan = [(sim(e["sim_finish"]) - sim(e["sim_start"])).total_seconds() for e in awards]

    # Turnaround: submission to the task's own result, on the house's clock. A job runs its tasks back to back in
    # the logged order, each for a time in proportion to its FLOPs, so a task in a bundle finishes before the job
    # does. Unlike makespan (per job), this counts queueing behind the bidder's other jobs, and is the same unit
    # whether tasks are sold alone or in bundles.
    offsets = clock_offsets(events, house_bids)
    by_id = {t["task_id"]: t for t in tasks}
    turnaround = []
    for name, evs in events.items():
        if name not in offsets:
            continue
        for e in (e for e in evs if e["event"] == "finish"):
            start, finish = sim(e["sim_start"]), sim(e["sim_finish"])
            flops = [float(((by_id.get(t) or {}).get("spec") or {}).get("resources", {}).get("flops") or 0)
                     for t in e["tasks"]]
            total, done = sum(flops), 0.0
            for task_id, f in zip(e["tasks"], flops):
                done += f
                share = done / total if total else 1.0
                if task_id in by_id:
                    ready = start + (finish - start) * share
                    turnaround.append((ready - cf.parse_time(by_id[task_id]["submitted_at"])).total_seconds()
                                      + offsets[name])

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
    # The bidders' logged energy misses the start of a job whose award they noticed a tick late (more so with many
    # small jobs), so task energy is runtime x the bidder's marginal power. The grid share is taken from the logged
    # energy, which is a fair sample of it. A bidder whose power is unknown keeps its logged energy.
    kw = kw or {}
    events_of = {id(e): name for name, evs in events.items() for e in evs}
    logged = sum(e["energy_kwh"] for e in finishes)
    energy = sum((sim(e["sim_finish"]) - sim(e["sim_start"])).total_seconds() / 3600 * kw[events_of[id(e)]]
                 if events_of[id(e)] in kw else e["energy_kwh"] for e in finishes)
    green = 1 - sum(e["grid_kwh"] for e in finishes) / logged if logged > 0 else None
    grid = energy * (1 - green) if green is not None else 0.0
    return {
        "time_to_award_s": percentiles(to_award),
        "turnaround_s": percentiles(turnaround),  # submission to the task's result, queueing included
        "makespan_s": percentiles(makespan),      # per job (award): its runtime, all its tasks back to back
        "completion_rate": finished_tasks / max(1, sum(len(e["tasks"]) for e in awards)),
        "expiry_rate": sum(1 for t in tasks if t["status"] in ("expired", "unallocated")) / n if n else 0.0,
        "utilisation": utilisation,
        "fairness_wins": jain(wins),
        "energy_kwh_per_task": energy / max(1, finished_tasks),
        "energy_kwh_per_task_logged": logged / max(1, finished_tasks),  # as the bidders measured it (see above)
        "grid_kwh_per_task": grid / max(1, finished_tasks),
        "green_share": green,  # share of task energy from the sites' own surplus
        "throughput_tasks_per_min": len(awarded) / (wall / 60) if wall > 0 else None,
    }


def realised(run: cf.Run, actual: cf.Allocation) -> tuple[float, float, int, dict[str, float]]:
    """Over the awards whose jobs finished: the scheduling loss (cost as scheduled less cost as bid), the forecast
    loss (realised less scheduled cost), how many finished, and both losses per bidder.

    A bidder prices every open auction against the same free time, so a job won alongside others is queued behind
    them and can run in a dearer hour; its award event logs that cost as `scheduled_cost`. Without it (older logs)
    the job ran as bid, and the whole difference is forecast error."""
    finished = {(bidder, frozenset(e["tasks"])): e
                for bidder, evs in run.events.items() for e in evs if e["event"] == "finish"}
    scheduled = {(bidder, frozenset(e["tasks"])): e.get("scheduled_cost")
                 for bidder, evs in run.events.items() for e in evs if e["event"] == "award"}
    sched, forecast, count, per_bidder = 0.0, 0.0, 0, defaultdict(float)
    for award in actual.awards:
        event = finished.get((award.bidder, award.tasks))
        if event is None:
            continue
        planned = scheduled.get((award.bidder, award.tasks))
        planned = award.true_cost if planned is None else float(planned)
        sched += planned - award.true_cost
        forecast += event["realised_cost"] - planned
        count += 1
        per_bidder[award.bidder] += event["realised_cost"] - award.true_cost
    return sched, forecast, count, per_bidder


def ex_post_costs(run: cf.Run, actual: cf.Allocation) -> list[tuple[cf.Award, float, str]]:
    """Each award with what it really cost the winner: the realised cost once the job finished, else the cost as
    scheduled (after queueing behind the bidder's other wins), else the cost as bid. And which of the three it is.

    The bidder's own IR check (`bidder_ir_violations`) compares the payment with the cost as bid, which VCG
    guarantees. A bidder that prices every open auction against the same free time can still lose money once
    it wins several at once (the exposure problem), or through forecast error: that is what this measures."""
    def keyed(kind: str, field: str) -> dict:
        return {(bidder, frozenset(e["tasks"])): e.get(field)
                for bidder, evs in run.events.items() for e in evs if e["event"] == kind}
    realised_cost, scheduled_cost = keyed("finish", "realised_cost"), keyed("award", "scheduled_cost")
    out = []
    for award in actual.awards:
        key = (award.bidder, award.tasks)
        if realised_cost.get(key) is not None:
            out.append((award, float(realised_cost[key]), "realised"))
        elif scheduled_cost.get(key) is not None:
            out.append((award, float(scheduled_cost[key]), "scheduled"))
        else:
            out.append((award, award.true_cost, "bid"))
    return out


def queueing(events: dict[str, list[dict]]) -> dict:
    """How many won jobs had to wait for the bidder's other work, and for how long (simulated seconds)."""
    delays = [float(e.get("delay_s") or 0) for evs in events.values() for e in evs if e["event"] == "award"]
    waited = [d for d in delays if d > 0]
    return {"awards": len(waited), "of": len(delays), "delay_s": percentiles(waited)}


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
    sched_loss, forecast_loss, finished, forecast_by_bidder = realised(run, actual)

    w_opt, w_comb, w_truth, w_ach = best.welfare, truthful_comb.welfare, truthful.welfare, actual.welfare
    w_real = w_ach - sched_loss - forecast_loss
    total_value = sum(run.values.values())
    value = sum(a.value for a in actual.awards)
    payments = sum(a.payment for a in actual.awards)
    true_cost = sum(a.true_cost for a in actual.awards)
    post = ex_post_costs(run, actual)
    post_short = [(a, cost) for a, cost, _ in post if a.payment < cost]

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
            "ir_violations_ex_post": sum(1 for a, _ in post_short if a.bidder == name),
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
                "scheduling": sched_loss,  # queueing a job won alongside others (see `realised`)
                "forecast": forecast_loss,
            },
            "lost": cf.lost_value(run, actual.tasks, best.tasks),
            "late": {"awards": len(late), "tasks": sum(len(a.tasks) for a in late), "value": sum(a.value for a in late)},
            "true_cost": true_cost,  # the winners' true cost: with every task sold, the only part of welfare that varies
            # what bundling is worth on these bids: true-cost clearing, combinatorial less per task (0 without bundles)
            "bundling_gain": w_comb - truthful_by_solver[cf.PER_TASK.solver].welfare,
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
            # the same after the fact: against the realised (else scheduled) cost, see `ex_post_costs`
            "bidder_ir_violations_ex_post": len(post_short),
            "bidder_ir_shortfall_ex_post": sum(cost - a.payment for a, cost in post_short),
            "ex_post_basis": {basis: sum(1 for *_, b in post if b == basis) for basis in ("realised", "scheduled", "bid")},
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
        "qos": qos(tasks, auctions, run.events, run.house_bids, marginal_kw(directory)) | {"queueing": queueing(run.events)},
        "trace_id": trace_id(directory, run),
    }


def trace_id(directory: Path, run: cf.Run) -> str:
    """Which task trace the run replayed, so only runs on the same tasks are compared: a hash of trace.json, or of
    the sorted task values when there is none."""
    trace = directory / "trace.json"
    data = trace.read_bytes() if trace.exists() else json.dumps(sorted(run.values.values())).encode()
    return hashlib.sha256(data).hexdigest()[:12]


def compare(rows: dict[str, dict]) -> None:
    """Add each run's standing against the other runs on the same trace, under m["vs_best"] (not in metrics.json:
    it depends on which runs are compared). `optimum` is per run, from the bundles its bidders offered, so a per-task
    run, whose bidders only ever offered single tasks, has a lower optimum and looks fully efficient against it.
    The best optimum over the runs compared is the common yardstick."""
    best: dict[str, float] = defaultdict(lambda: float("-inf"))
    cheapest: dict[str, float] = defaultdict(lambda: float("inf"))
    for m in rows.values():
        best[m["trace_id"]] = max(best[m["trace_id"]], m["welfare"]["optimum"])
        cheapest[m["trace_id"]] = min(cheapest[m["trace_id"]], m["welfare"]["true_cost"])
    for m in rows.values():
        top, achieved = best[m["trace_id"]], m["welfare"]["achieved"]
        # Budgets dwarf costs, so efficiency stays near 1; with the same tasks sold, the cost ratio shows the gap
        m["vs_best"] = {"optimum": top, "gap": top - achieved, "efficiency": ratio(achieved, top),
                        "cost_ratio": ratio(m["welfare"]["true_cost"], cheapest[m["trace_id"]])}


def fmt(value) -> str:
    if value is None:
        return "-"
    if isinstance(value, float) and 0.999 <= value < 1:
        return f"{value:.6f}"  # an efficiency just below 1 would otherwise print as 1.000
    if isinstance(value, float):
        return f"{value:.3f}" if value == 0 or abs(value) >= 0.01 else f"{value:.2e}"
    return str(value)


def table(rows: dict[str, dict], columns: list[tuple[str, callable]], width: int = 18) -> str:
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
    ("loss_sched", lambda m: m["welfare"]["losses"].get("scheduling")),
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
    ("IR_x_post", lambda m: m["market"].get("bidder_ir_violations_ex_post")),
    ("late_tasks", lambda m: m["welfare"]["late"]["tasks"]),
    ("unmatched", lambda m: m["checks"]["unmatched_awards"]),
    ("replay_x", lambda m: m["checks"]["replay_mismatches"]),
    ("coverage", lambda m: m["welfare"]["realised_coverage"]),
]


def p95(key):
    return lambda m: m["qos"][key]["p95"] if m["qos"][key] else None


COMPARE = [
    ("trace", lambda m: m["trace_id"][:8]),
    ("optimum", lambda m: m["welfare"]["optimum"]),
    ("best_optimum", lambda m: m["vs_best"]["optimum"]),
    ("achieved", lambda m: m["welfare"]["achieved"]),
    ("gap_vs_best", lambda m: m["vs_best"]["gap"]),
    ("eff_vs_best", lambda m: m["vs_best"]["efficiency"]),
    ("true_cost", lambda m: m["welfare"]["true_cost"]),
    ("cost_vs_min", lambda m: m["vs_best"]["cost_ratio"]),
    ("bundling_gain", lambda m: m["welfare"]["bundling_gain"]),
]
QOS = [
    ("award_p95_s", p95("time_to_award_s")),
    ("turnaround_p95_s", p95("turnaround_s")),
    ("job_p95_s", p95("makespan_s")),
    ("queued", lambda m: ratio(m["qos"]["queueing"]["awards"], m["qos"]["queueing"]["of"])),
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
    compare(rows)
    print("Welfare (price units)")
    print(table(rows, WELFARE))
    print("\nAgainst the best of these runs on the same trace (efficiency above is against each run's own optimum)")
    print(table(rows, COMPARE))
    print("\nPayments and checks")
    print(table(rows, MARKET))
    print("\nQuality of service")
    print(table(rows, QOS))


if __name__ == "__main__":
    main()
