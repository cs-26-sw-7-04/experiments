"""Combine the metrics of every seed of every experiment: mean, spread and 95% confidence interval per metric.

    make summary                                  # every results/<experiment>/seed-<n>/metrics.json
    make summary BASELINE=truthful-baseline       # plus paired differences against that experiment

Runs that share a seed share the task trace, so with a baseline each experiment is also compared seed by seed
(experiment minus baseline on the same seed), which removes the trace-to-trace variation from the comparison.

Writes results/summary.csv (one row per experiment and metric; nested metrics are flattened to dotted names, e.g.
welfare.losses.strategic or bidders.alice.utility) and prints the headline metrics.
"""
import argparse
import csv
import json
import math
import statistics
from collections import defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parent

# Two-sided 95% Student t critical values by degrees of freedom; beyond 30 the normal value is close enough
T95 = [12.706, 4.303, 3.182, 2.776, 2.571, 2.447, 2.365, 2.306, 2.262, 2.228, 2.201, 2.179, 2.160, 2.145, 2.131,
       2.120, 2.110, 2.101, 2.093, 2.086, 2.080, 2.074, 2.069, 2.064, 2.060, 2.056, 2.052, 2.048, 2.045, 2.042]

HEADLINE = [
    "welfare.efficiency", "welfare.achieved", "welfare.truthful", "welfare.optimum", "welfare.losses.strategic",
    "welfare.losses.mechanism", "welfare.losses.fragmentation", "allocation_rate", "market.overpayment_ratio",
    "market.submitter_surplus", "market.bidder_utility", "qos.time_to_award_s.p95", "qos.fairness_wins",
]


def flatten(metrics: dict, prefix: str = "") -> dict[str, float]:
    """Numeric leaves under dotted names. Booleans, strings and missing values are left out."""
    flat = {}
    for key, value in metrics.items():
        name = f"{prefix}{key}"
        if isinstance(value, dict):
            flat.update(flatten(value, name + "."))
        elif isinstance(value, (int, float)) and not isinstance(value, bool):
            flat[name] = float(value)
    return flat


def stats(values: list[float]) -> dict:
    n = len(values)
    mean = statistics.fmean(values)
    std = statistics.stdev(values) if n > 1 else 0.0
    half = (T95[n - 2] if n - 1 <= len(T95) else 1.96) * std / math.sqrt(n) if n > 1 else None
    return {"n": n, "mean": mean, "std": std,
            "ci95_low": None if half is None else mean - half, "ci95_high": None if half is None else mean + half}


def load(results: Path) -> dict[str, dict[int, dict[str, float]]]:
    """experiment -> seed -> flattened metrics."""
    runs: dict[str, dict[int, dict[str, float]]] = defaultdict(dict)
    for path in sorted(results.glob("*/seed-*/metrics.json")):
        seed = int(path.parent.name.removeprefix("seed-"))
        runs[path.parent.parent.name][seed] = flatten(json.loads(path.read_text()))
    return runs


def summarise(runs: dict[str, dict[int, dict[str, float]]], baseline: str | None) -> list[dict]:
    rows = []
    for experiment, seeds in sorted(runs.items()):
        metrics = sorted({m for flat in seeds.values() for m in flat})
        for metric in metrics:
            values = [flat[metric] for flat in seeds.values() if metric in flat]
            row = {"experiment": experiment, "metric": metric, **stats(values)}
            if baseline and baseline in runs and experiment != baseline:
                paired = [flat[metric] - runs[baseline][seed][metric] for seed, flat in seeds.items()
                          if metric in flat and metric in runs[baseline].get(seed, {})]
                if paired:
                    diff = stats(paired)
                    row.update({"diff_n": diff["n"], "diff_mean": diff["mean"], "diff_ci95_low": diff["ci95_low"],
                                "diff_ci95_high": diff["ci95_high"]})
            rows.append(row)
    return rows


def fmt(value) -> str:
    return "-" if value is None else f"{value:.3f}"


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--results", type=Path, default=ROOT / "results")
    ap.add_argument("--baseline", help="Experiment name to compare every other experiment with, seed by seed")
    ap.add_argument("--out", type=Path, default=None, help="CSV to write (default results/summary.csv)")
    args = ap.parse_args()

    runs = load(args.results)
    if not runs:
        raise SystemExit(f"no metrics.json under {args.results}")
    if args.baseline and args.baseline not in runs:
        raise SystemExit(f"baseline {args.baseline!r} not found; have: {', '.join(sorted(runs))}")
    rows = summarise(runs, args.baseline)
    out = args.out or args.results / "summary.csv"
    columns = ["experiment", "metric", "n", "mean", "std", "ci95_low", "ci95_high",
               "diff_n", "diff_mean", "diff_ci95_low", "diff_ci95_high"]
    with out.open("w", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=columns)
        writer.writeheader()
        writer.writerows(rows)

    by_key = {(r["experiment"], r["metric"]): r for r in rows}
    width = max(len(e) for e in runs) + 2
    for metric in HEADLINE:
        print(f"\n{metric}" + (f"   (paired difference vs {args.baseline})" if args.baseline else ""))
        for experiment in sorted(runs):
            r = by_key.get((experiment, metric))
            if r is None:
                continue
            line = f"  {experiment.ljust(width)} {fmt(r['mean'])}  [{fmt(r['ci95_low'])}, {fmt(r['ci95_high'])}]  n={r['n']}"
            if "diff_mean" in r:
                line += f"   diff {fmt(r['diff_mean'])}  [{fmt(r['diff_ci95_low'])}, {fmt(r['diff_ci95_high'])}]"
            print(line)
    print(f"\nwrote {out}")


if __name__ == "__main__":
    main()
