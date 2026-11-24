# Runbook: running the experiments

Two kinds of experiment:

| Kind | Needs the cluster? | What it answers |
|---|---|---|
| **A. Offline** (solver correctness and speed) | **No** | Do all solvers agree? How fast is each at realistic sizes? |
| **B. Cluster** (welfare and QoS) | **Yes** (k3d, house, bidders) | Welfare, efficiency and QoS for each bidder/task/house configuration |

Do A first: it is quick and needs nothing but `uv`. Run every command from the project root unless stated.

## Part A: offline (no cluster)

1. Build the C solver library:
   `make -C auction-house-main/src/vcg`
2. Run the tests (all should pass, 89 at last count):
   `cd auction-house-main && uv run pytest -q`
   Passing means brute force and C algorithms 0-3 agree on welfare and payments.
3. Time every solver on synthetic auctions:
   `cd experiments && make scalability`
   Result: `experiments/results/scalability.csv`. Expect C algorithm 0 and the Python brute force to time out on the larger sizes (that is the finding); algorithms 1-3 finish.

## Part B: on the cluster

### B0. One-time prerequisites
Installed: `docker` (running), `k3d`, `kubectl`, `helm`, `uv`. Check the cluster tools with `make -C auction-house-main cluster-check`.

### B1. Bring up the cluster and the house
1. `cd auction-house-main`
2. `make cluster-create` (k3d cluster `auction`, 5 labelled agent nodes: alice, bob, carol, dave, eli; house reachable at `localhost:7777`).
3. `make deploy-up` (builds the image with the C library, imports it, deploys).
4. Check: `make deploy-status` shows the house pod running, and `curl localhost:7777/health` answers.

### B2. Build the bidder image
The image must be rebuilt, because it now contains `configs/` and the BIDLOG output.
1. `cd Bidder-Simulation-Kubernetes_stuff`
2. `make build` (builds `bidder:dev` and loads it into the cluster).
Do **not** run `make up`: the experiment runner deploys the bidders itself, with the bidder list from each experiment config.

### B3. Smoke test: one experiment, one seed
1. `cd experiments`
2. `make run EXP=configs/truthful-baseline.yaml SEED=1`
   The runner reconfigures and restarts the house, deploys the bidders, submits the trace, waits until nothing is pending, exports the data, removes the bidders and analyses. Allow a few minutes.
3. Check `results/truthful-baseline/seed-1/` has `auctions.json`, `tasks.json`, `bidders/*.jsonl` and `metrics.json`.
   If `bidders/*.jsonl` are empty, the bidder image is old (redo B2). If `awards_without_log` in `metrics.json` is not 0, some awards could not be matched with bidder logs.

### B4. Run everything
`make all SEEDS="1 2 3"`
Runs every config in `configs/` (truthful-baseline, per-task-vickrey, markup-bidders) for every seed, then prints the comparison. Time is roughly configs x seeds x the smoke-test time. If short on time, use `SEEDS="1"` or `CONFIGS=configs/truthful-baseline.yaml`.

### B5. Read the results
- `make analyze` reprints the welfare and QoS tables for all of `results/`.
- Per run: `results/<experiment>/seed-<n>/metrics.json`.
- Compare configs per seed, then average across seeds. Which metrics to look at first: see the priority list in `QOS_METRICS.md`.

### B6. Clean up
- Bidders are removed after each run. To stop everything: `make -C auction-house-main deploy-down`, `make -C auction-house-main cluster-delete`.

## Adding an experiment
Copy a file in `experiments/configs/`, change `name` and the house/bidder settings, and run `make run EXP=...`. Bidder names must be among alice, bob, carol, dave, eli (one per node). Bidder strategy and hardware come from `Bidder-Simulation-Kubernetes_stuff/configs/`.

## Known limits
- Tasks stay `executing` (the `logging` deployer runs no real Jobs); the runner waits for "nothing pending", and analysis uses awards and bidder logs.
- Bidders replay data in real time, so a run takes real minutes.
- Nothing in Part B has been run yet; the first smoke test (B3) is the real test of the runner.
