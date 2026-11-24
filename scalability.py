"""How long does clearing take as the auction grows? Needs no cluster.

    make scalability

Clearing runs the solver once, and once more for each winner (the Clarke pivot), and it must finish well inside the
bidding window and the house's tick. This times the `vcg` engine on synthetic bids (random asks, bundles of 1-3 tasks)
for each solver and size, and writes results/scalability.csv.
"""
import argparse
import csv
import multiprocessing
import random
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path

from auction_house import components, plugins  # noqa: F401 (importing components registers the solvers)
from auction_house.domain import Bid, BundleBid

ROOT = Path(__file__).resolve().parent
# label -> (solver name, options). The C library's algorithm 0 is its brute force, 1 is branch and bound.
SOLVERS = {
    "c-brute-force": ("vcg_combinatorial", {"algorithm": 0}),
    "c-branch-and-bound": ("vcg_combinatorial", {"algorithm": 1}),
    "c-fast-pivots": ("vcg_combinatorial", {"algorithm": 2}),
    "c-parallel-pivots": ("vcg_combinatorial", {"algorithm": 3}),
    "per-task": ("per-task", {}),
    #"python-brute-force": ("brute-force", {}),
}
# (tasks, bidders, bundles per bidder). The house allows at most 64 tasks per auction and 128 bundles per bid.
SIZES = [(8, 4, 16), (16, 4, 32), (32, 6, 64), (64, 4, 128), (64, 8, 128)]
# The brute-force search is exponential in the bidders, so it only gets the small sizes
BRUTE_FORCE_MAX = (16, 4, 32)


def synthetic(rng: random.Random, tasks: int, bidders: int, bundles: int):
    ids = [uuid.UUID(int=rng.getrandbits(128)) for _ in range(tasks)]  # seeded, so every solver gets the same auction
    values = {t: rng.randint(50, 200) for t in ids}
    bids = []
    for b in range(bidders):
        offers = sorted({tuple(sorted(rng.sample(ids, rng.randint(1, 3)))) for _ in range(bundles)})
        bids.append(Bid(auction_id=uuid.uuid4(), bidder_id=f"bidder{b}", placed_at=datetime.now(timezone.utc),
                        bundles=tuple(BundleBid(tasks=frozenset(o), price=sum(rng.randint(10, 80) for _ in o)) for o in offers)))
    return values, bids


def clear_once(label: str, size: tuple[int, int, int], seed: int, result) -> None:
    name, options = SOLVERS[label]
    solver = plugins.solvers.create(plugins.ComponentSpec(name=name, options=options))
    engine = plugins.engines.create(plugins.ComponentSpec(name="vcg"), solver=solver)
    values, bids = synthetic(random.Random(seed), *size)
    started = time.perf_counter()
    outcome = engine.clear(values, bids)
    result.put((time.perf_counter() - started, len(outcome.awards), outcome.welfare))


def timed(label: str, size: tuple[int, int, int], seed: int, timeout: float) -> dict:
    """Run one clearing in its own process, so a solver that never returns can be given up on."""
    result = multiprocessing.Queue()
    process = multiprocessing.Process(target=clear_once, args=(label, size, seed, result))
    process.start()
    process.join(timeout)
    if process.is_alive():
        process.terminate()
        return {"seconds": None, "winners": None, "welfare": None}
    seconds, winners, welfare = result.get()
    return {"seconds": round(seconds, 4), "winners": winners, "welfare": welfare}


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--solvers", nargs="+", choices=SOLVERS, default=list(SOLVERS))
    ap.add_argument("--repeats", type=int, default=3)
    ap.add_argument("--seed", type=int, default=1)
    ap.add_argument("--timeout", type=float, default=30, help="Seconds before a clearing is given up (recorded as empty)")
    args = ap.parse_args()

    rows = []
    for label in args.solvers:
        for size in SIZES:
            if label == "python-brute-force" and size > BRUTE_FORCE_MAX:
                continue
            for repeat in range(args.repeats):
                rows.append({"solver": label, "tasks": size[0], "bidders": size[1], "bundles_per_bidder": size[2],
                             "repeat": repeat, **timed(label, size, args.seed + repeat, args.timeout)})
                print(rows[-1], flush=True)
    path = ROOT / "results" / "scalability.csv"
    with path.open("w", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)
    print(f"wrote {path}")


if __name__ == "__main__":
    main()
