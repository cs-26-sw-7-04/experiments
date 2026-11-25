"""Run one experiment against a running k3d cluster (see `make cluster-create`, `make deploy-up` in the house).

    make run EXP=configs/truthful-vs-markup.yaml SEED=1

It configures the house, deploys the bidders listed in the experiment, replays a seeded task trace, waits until every
task has been through its auctions, and saves everything in results/<name>/seed-<seed>/. The house runs with the `logging`
deployer, so no real Jobs start; see RESULT-REPORT in the bidder's data_simulator.py if you want tasks to complete.
Every step is a plain kubectl, helm or HTTP call, so any of them can also be done by hand.
"""
import argparse
import json
import shutil
import subprocess
import sys
import time
from pathlib import Path
from urllib.request import Request, urlopen

import yaml

ROOT = Path(__file__).resolve().parent
BIDDERS = ROOT.parent / "Bidder-Simulation"
SUBMITTER = ROOT.parent / "sudoku-solver" / "seeded_submitter.py"
NS = "auction"
HOUSE_URL = "http://localhost:7777"
OPERATOR_KEY = "op-key"
OPEN_STATES = {"pending", "in_auction"}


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


def deploy_bidders(bidders: list[dict], out: Path) -> None:
    defaults = yaml.safe_load((BIDDERS / "bidders.yaml").read_text())["defaults"]
    values = {"defaults": defaults, "bidders": [{
        "name": b["name"],
        "apiKey": f"{b['name']}-key",
        "nodeSelector": {"auction/bidder": b["name"]},
        "args": ["run-data", f"--config={b['config']}", f"--tick-seconds={b.get('tick_seconds', 5)}",
                 *b.get("args", [])],
    } for b in bidders]}
    (out / "bidders-values.yaml").write_text(yaml.safe_dump(values))
    sh("helm", "upgrade", "--install", "bidders", str(BIDDERS / "chart"), "-n", NS, "-f", str(out / "bidders-values.yaml"))
    sh("kubectl", "-n", NS, "rollout", "restart", "deploy", "-l", "app=bidder")  # fresh simulation state
    for b in bidders:
        sh("kubectl", "-n", NS, "rollout", "status", f"deploy/bidder-{b['name']}", "--timeout=180s")


def make_trace(trace: dict, seed: int) -> Path:
    path = ROOT / "traces" / f"{trace['preset']}-{trace.get('tasks', 'default')}-seed{seed}.json"
    if not path.exists():
        cmd = [sys.executable, str(SUBMITTER), "generate", "--seed", str(seed), "--preset", trace["preset"], "--out", str(path)]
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

    trace = make_trace(exp["trace"], seed)
    shutil.copy(trace, out / "trace.json")
    configure_house(exp.get("house", {}))
    deploy_bidders(exp["bidders"], out)
    time.sleep(exp.get("warmup_s", 30))  # let the bidders connect before the first auction opens

    cmd = [sys.executable, str(SUBMITTER), "submit", str(trace), "--url", HOUSE_URL, "--ids-out", str(out / "submitted.json")]
    if exp["trace"].get("burst"):
        cmd.append("--burst")
    submitter = subprocess.Popen(cmd, cwd=SUBMITTER.parent)
    trace_s = json.loads(trace.read_text())["tasks"][-1]["at_s"]
    wait_until_settled(submitter, exp.get("timeout_s", trace_s + 900))
    submitter.wait()

    (out / "auctions.json").write_text(json.dumps(operator("/operator/auctions"), indent=1))
    (out / "tasks.json").write_text(json.dumps(operator("/operator/tasks"), indent=1))
    for b in exp["bidders"]:
        logs = subprocess.run(["kubectl", "-n", NS, "logs", f"deploy/bidder-{b['name']}", "--tail=-1"],
                              capture_output=True, text=True, check=True).stdout
        (out / "bidders" / f"{b['name']}.jsonl").write_text(
            "".join(line.removeprefix("BIDLOG ") + "\n" for line in logs.splitlines() if line.startswith("BIDLOG ")))
    if not args.keep_bidders:
        sh("helm", "uninstall", "bidders", "-n", NS)
    sh(sys.executable, str(ROOT / "analyze.py"), str(out))


if __name__ == "__main__":
    main()
