"""Run one experiment against a running k3d cluster (see `make cluster-create`, `make deploy-up` in the house).

    make run EXP=configs/truthful-vs-markup.yaml SEED=1

It configures the house, deploys the bidders listed in the experiment, replays a seeded task trace, waits until every
task has been through its auctions, and saves everything in results/<name>/seed-<seed>/. The house runs with the `logging`
deployer, so no real Jobs start; see RESULT-REPORT in the bidder's data_simulator.py if you want tasks to complete.
Every step is a plain kubectl, helm or HTTP call, so any of them can also be done by hand.

Optional experiment keys, besides name, trace, house and bidders:
  warmup_s                    seconds to let the bidders connect before the trace starts (30)
  timeout_s                   seconds to wait for every task to leave pending/in_auction (trace length + 900)
  drain_s                     seconds to then wait for the bidders to finish the jobs they won, so the realised
                              welfare covers every award (3600; 0 skips it). It returns as soon as every job is done; jobs won together run one
                              after another, so a bidder that wins many can be busy for a long time
  start_offset_days_per_seed  shift every bidder's --start-time by seed x this many days, so seeds also vary the
                              weather and not only the trace (0)
  price_unit                  currency per auction price unit (1e-9). The house only handles integers, so this sets
                              their resolution: the trace's budgets are generated in it, and every bidder is given the
                              matching --price-unit (kWh per unit) and --operational-cost (units per minute)
  operational_cost_per_min    the bidders' non-electricity cost per minute of runtime, in currency (1e-7)
"""
import argparse
import json
import shutil
import subprocess
import sys
import time
from datetime import datetime, timedelta
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import Request, urlopen

import yaml

ROOT = Path(__file__).resolve().parent
BIDDERS = ROOT.parent / "Bidder-Simulation"
SUBMITTER = ROOT.parent / "sudoku-solver" / "seeded_submitter.py"
NS = "auction"
HOUSE_URL = "http://localhost:7777"
OPERATOR_KEY = "op-key"
OPEN_STATES = {"pending", "in_auction"}
PRICE_UNIT = 1e-9  # currency per auction unit: fine enough that a job on free surplus still costs tens of units
OPERATIONAL_COST_PER_MIN = 1e-7  # currency per minute of runtime (0.1 units at the bidders' default unit of 1e-6)


def sh(*cmd: str, **kw) -> subprocess.CompletedProcess:
    print("+", " ".join(cmd), flush=True)
    return subprocess.run(cmd, check=True, **kw)


def operator(path: str, method: str = "GET"):
    request = Request(f"{HOUSE_URL}{path}", method=method, headers={"X-API-Key": OPERATOR_KEY})
    with urlopen(request, timeout=30) as response:
        return json.load(response)


def configure_house(house: dict) -> None:
    env = {
        "AH_AUTO_RUN": "true",
        "AH_DEPLOYER__NAME": "logging",
        # Must be overridden, not removed: the ConfigMap (envFrom) sets the kubernetes deployer's options
        "AH_DEPLOYER__OPTIONS": "{}",
        "AH_ENGINE__NAME": house.get("engine", "vcg"),
        "AH_SOLVER__NAME": house.get("solver", "vcg_combinatorial"),
        # The C library's default algorithm 0 is a brute force that does not return for ~32 tasks and 6 bidders
        "AH_SOLVER__OPTIONS": json.dumps(house.get(
            "solver_options", {"algorithm": 3} if house.get("solver", "vcg_combinatorial") == "vcg_combinatorial" else {})),
        "AH_GROUPER__OPTIONS": json.dumps({"size": house.get("grouper_size", 64)}),
        "AH_BIDDING_WINDOW": house.get("bidding_window", "PT1M"),
        "AH_MAX_ROUNDS": str(house.get("max_rounds", 3)),
        "AH_TICK": house.get("tick", "PT10S"),
    }
    sh("kubectl", "-n", NS, "set", "env", "deploy/auction-house",
       *(f"{k}={v}" for k, v in env.items()))
    sh("kubectl", "-n", NS, "rollout", "restart", "deploy/auction-house")  # also empties the in-memory state
    sh("kubectl", "-n", NS, "rollout", "status", "deploy/auction-house", "--timeout=120s")
    for _ in range(30):
        try:
            if json.load(urlopen(f"{HOUSE_URL}/health", timeout=5)).get("status") == "ok":
                return
        except OSError:
            pass
        time.sleep(2)
    sys.exit("the house did not become healthy")


def shift_start(args: list[str], days: float) -> list[str]:
    """Move a `--start-time=...` argument by `days`."""
    if not days:
        return args
    shifted = []
    for arg in args:
        if arg.startswith("--start-time="):
            start = datetime.fromisoformat(arg.split("=", 1)[1].replace("Z", "+00:00")) + timedelta(days=days)
            arg = "--start-time=" + start.strftime("%Y-%m-%dT%H:%M:%SZ")
        shifted.append(arg)
    return shifted


def pricing_args(trace: dict, operational_cost_per_min: float) -> list[str]:
    """The bidder flags that put asks in the same unit as the trace's budgets."""
    pricing = trace["pricing"]
    unit = pricing["currency_per_unit"]
    return [f"--price-unit={unit / pricing['import_price_per_kwh']:.12g}",  # kWh of grid energy per unit
            f"--operational-cost={operational_cost_per_min / unit:.12g}"]  # units per minute


def deploy_bidders(bidders: list[dict], out: Path, offset_days: float = 0, pricing: list[str] = ()) -> None:
    defaults = yaml.safe_load((BIDDERS / "bidders.yaml").read_text())["defaults"]
    values = {"defaults": defaults, "bidders": [{
        "name": b["name"],
        "apiKey": f"{b['name']}-key",
        "nodeSelector": {"auction/bidder": b["name"]},
        # After --config, so these override the config file; a bidder's own args come last and override everything
        "args": ["run-data", f"--config={b['config']}", f"--tick-seconds={b.get('tick_seconds', 5)}", *pricing,
                 *shift_start(b.get("args", []), offset_days)],
    } for b in bidders]}
    (out / "bidders-values.yaml").write_text(yaml.safe_dump(values))
    sh("helm", "upgrade", "--install", "bidders", str(BIDDERS / "chart"), "-n", NS, "-f", str(out / "bidders-values.yaml"))
    sh("kubectl", "-n", NS, "rollout", "restart", "deploy", "-l", "app=bidder")  # fresh simulation state
    for b in bidders:
        sh("kubectl", "-n", NS, "rollout", "status", f"deploy/bidder-{b['name']}", "--timeout=180s")


def make_trace(trace: dict, seed: int, price_unit: float) -> Path:
    # The unit is in the name: budgets differ between units, so a trace for another unit must not be reused
    path = ROOT / "traces" / f"{trace['preset']}-{trace.get('tasks', 'default')}-seed{seed}-unit{price_unit:g}.json"
    if not path.exists():
        cmd = [sys.executable, str(SUBMITTER), "generate", "--seed", str(seed), "--preset", trace["preset"],
               "--price-unit", repr(price_unit), "--out", str(path)]
        if "tasks" in trace:
            cmd += ["--tasks", str(trace["tasks"])]
        sh(*cmd, cwd=SUBMITTER.parent)
    return path


def wait_until_settled(submitter: subprocess.Popen, timeout_s: float) -> None:
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        time.sleep(5)
        if submitter.poll() is None:
            continue
        tasks = operator("/operator/tasks")
        print(f"  {len(tasks)} tasks, still open: {sum(t['status'] in OPEN_STATES for t in tasks)}", flush=True)
        if tasks and not any(t["status"] in OPEN_STATES for t in tasks):
            return
    print("timeout: some tasks never left pending/in_auction; exporting anyway")


def bidder_log(name: str) -> list[str]:
    """The BIDLOG lines of a bidder's log, without the prefix."""
    logs = subprocess.run(["kubectl", "-n", NS, "logs", f"deploy/bidder-{name}", "--tail=-1"],
                          capture_output=True, text=True, check=True).stdout
    return [line.removeprefix("BIDLOG ") for line in logs.splitlines() if line.startswith("BIDLOG ")]


def wait_for_jobs(bidders: list[dict], timeout_s: float) -> None:
    """Wait until every bidder has finished the jobs it won, so the realised cost of every award is logged.

    Bidders run on wall-clock time, so a job won near the end can take its whole (simulated = real) runtime.
    They also only poll for their assignments once a tick, so an auction that closed just now may not have reached
    their log yet: first wait until every bidder has logged an award for each award the house gave it."""
    expected: dict[str, int] = {}
    for auction in operator("/operator/auctions"):
        for award in (auction.get("outcome") or {}).get("awards", []):
            expected[award["bidder_id"]] = expected.get(award["bidder_id"], 0) + 1
    deadline = time.monotonic() + timeout_s
    while True:
        seen = {b["name"]: 0 for b in bidders}
        awarded = finished = 0
        for b in bidders:
            for line in bidder_log(b["name"]):
                event = json.loads(line)
                if event["event"] == "award":
                    awarded += 1
                    seen[b["name"]] += 1
                elif event["event"] == "finish":
                    finished += 1
        missing = {name: n - seen.get(name, 0) for name, n in expected.items() if seen.get(name, 0) < n}
        print(f"  awards logged: {awarded}/{sum(expected.values())}, jobs finished: {finished}/{awarded}", flush=True)
        if (not missing and finished >= awarded) or time.monotonic() >= deadline:
            if missing:
                print(f"drain timeout: awards not yet seen by bidders {missing}; their QoS and realised cost are missing")
            if finished < awarded:
                print("drain timeout: some jobs still running; realised welfare will not cover them")
            return
        time.sleep(15)


def export_bids(auctions: list[dict]) -> list[dict] | None:
    """Every sealed bid, from the house. None if the house is too old to have the endpoint."""
    bids = []
    for auction in auctions:
        try:
            bids += operator(f"/operator/auctions/{auction['auction_id']}/bids")
        except HTTPError as error:
            if error.code in (404, 405):
                print("the house has no bids endpoint; skipping bids.json (rebuild the house image)")
                return None
            raise
    return bids


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("experiment", type=Path)
    ap.add_argument("--seed", type=int)
    ap.add_argument("--keep-bidders", action="store_true", help="Leave the bidders running afterwards")
    args = ap.parse_args()

    exp = yaml.safe_load(args.experiment.read_text())
    seed = args.seed if args.seed is not None else exp.get("seed", 1)
    out = ROOT / "results" / exp["name"] / f"seed-{seed}"
    (out / "bidders").mkdir(parents=True, exist_ok=True)
    shutil.copy(args.experiment, out / "experiment.yaml")

    trace = make_trace(exp["trace"], seed, exp.get("price_unit", PRICE_UNIT))
    shutil.copy(trace, out / "trace.json")
    configure_house(exp.get("house", {}))
    pricing = pricing_args(json.loads(trace.read_text()), exp.get("operational_cost_per_min", OPERATIONAL_COST_PER_MIN))
    deploy_bidders(exp["bidders"], out, seed * exp.get("start_offset_days_per_seed", 0), pricing)
    time.sleep(exp.get("warmup_s", 30))  # let the bidders connect before the first auction opens

    cmd = [sys.executable, str(SUBMITTER), "submit", str(trace), "--url", HOUSE_URL, "--ids-out", str(out / "submitted.json")]
    if exp["trace"].get("burst"):
        cmd.append("--burst")
    submitter = subprocess.Popen(cmd, cwd=SUBMITTER.parent)
    trace_s = json.loads(trace.read_text())["tasks"][-1]["at_s"]
    wait_until_settled(submitter, exp.get("timeout_s", trace_s + 900))
    submitter.wait()
    if exp.get("drain_s", 3600) > 0:
        wait_for_jobs(exp["bidders"], exp.get("drain_s", 3600))

    auctions = operator("/operator/auctions")
    (out / "auctions.json").write_text(json.dumps(auctions, indent=1))
    (out / "tasks.json").write_text(json.dumps(operator("/operator/tasks"), indent=1))
    if (bids := export_bids(auctions)) is not None:
        (out / "bids.json").write_text(json.dumps(bids, indent=1))
    for b in exp["bidders"]:
        (out / "bidders" / f"{b['name']}.jsonl").write_text("".join(line + "\n" for line in bidder_log(b["name"])))
    if not args.keep_bidders:
        sh("helm", "uninstall", "bidders", "-n", NS)
    sh(sys.executable, str(ROOT / "analyze.py"), str(out))


if __name__ == "__main__":
    main()
