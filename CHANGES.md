# Changes for the welfare experiments

Goal: measure the social welfare the combinatorial VCG auction achieves, for different bidder configurations and task sets, and compare it with baselines. Nothing here has been run on the k3d cluster yet; the house tests (89) and the scalability script were run locally.

## Auction house (`auction-house-main`)

| Change | File | Why |
|---|---|---|
| Grouper default size 64 (was smaller) | `components/grouper.py` | Matches the bundle limits; less distortion. |
| `all_auctions()` and `all_tasks()` | `house.py` | Export everything for analysis. |
| `GET /operator/auctions`, `GET /operator/tasks` | `api/routes.py` | Operator-only endpoints that return all outcomes and tasks. |
| New solver `per-task` | `components/solver_per_task.py`, registered in `components/__init__.py` | Baseline: each task is its own Vickrey (second-price) auction using only single-task bundles. A bidder may win several tasks. |
| C solver option `algorithm: 1` (branch and bound) | `k8s/house.yaml` | Brute force (0) does not finish at realistic sizes. |
| Tests repaired and extended | `tests/` | See below. |

Not changed: the domain model and core auction logic.

### Tests
All stale tests were rewritten for the bundle model (`grouper=`, `solver=brute-force`, bundle bids, `task_ids` in assignments).
- `test_clearing.py`: parametrised over brute force and C algorithms 0-3 (0 brute force, 1 branch and bound, 2 fast pivots, 3 parallel pivots). Covers second price, payment capped at value, XOR bundles, exclusion, pay-as-bid, per-task, a random equivalence test across all solvers, and a random truthfulness test.
- `test_house.py`, `test_api.py`, `test_announcement.py`: updated; new tests for the operator list endpoints and role enforcement.
- `solver_c_vcg_old.py` is stale and untested; it is still in the repo (candidate for deletion).

## Bidders (`Bidder-Simulation-Kubernetes_stuff`)

- `bidder/pricing.py`: `select_bundles` keeps all single-task bundles and fills the cap with the cheapest-per-task combinations (instead of truncating arbitrarily); `PricedBid.true_cost_units`; `combine_singles` builds a combined bid from singles when the per-task house awards several tasks.
- `bidder/eventlog.py` (new): prints `BIDLOG {json}` lines (bid with ask and true cost, award, finish with realised cost). Analysis reads these to compute true welfare.
- `data_simulator.py`: emits the events above. The code that reports results to the house is commented out under a `RESULT-REPORT (toggle)` comment (easy to find): with real Jobs both the Job and the simulator report, which gives a 403.
- `Dockerfile`: copies `configs/` into the image (**rebuild the image**).
- `bidders.yaml`: fifth bidder renamed `eve` -> `eli` (name, apiKey, node label).

## Task workload

`sudoku-solver-alignment/seeded_submitter.py` (new): deterministic task traces.
- `generate --seed --preset {light,heavy,tight,cheap} [--tasks N] --out`
- `submit <trace> --url --key [--burst] [--speed]`
- Realistic FLOP counts (5-120 s on the reference Jetson) and budgets in micro-currency units.

## Experiments (`experiments/`, new)

- `configs/*.yaml`: `truthful-baseline`, `per-task-vickrey`, `markup-bidders`. Each defines the house settings (engine, solver, grouper, window), the trace preset and the bidders (alice, bob on mexico data; carol, dave on aau data). Bidders have different start times.
- `run_experiment.py`: configures and restarts the house, deploys the bidders with Helm, submits the trace, waits for clearing, exports `auctions.json`, `tasks.json` and the bidder logs, then runs the analysis. Output goes to `results/<name>/seed-<n>/`.
- `analyze.py`: writes `metrics.json` and prints a comparison table. Metrics: allocation rate, declared / true / realised welfare, the exact optimum and efficiency, payments, submitter surplus, bidder utility, rounds.
- `scalability.py`: times each solver (C algorithms 0-3, per-task, Python brute force) on seeded synthetic auctions; writes `results/scalability.csv`. No cluster needed.
- `Makefile`: `make run EXP= SEED=`, `make all SEEDS="1 2 3"` (every config, every seed, then comparison), `make analyze`, `make scalability`, `make trace`.

Comparisons: combinatorial VCG vs per-task Vickrey vs brute force (exact), and pay-as-bid as an engine baseline.

## How to run
1. Create the cluster and bring up the house (existing make targets).
2. Rebuild and deploy the bidder image (existing make target in the bidder repo).
3. `cd experiments && make all SEEDS="1 2 3"`
4. Solver speeds without a cluster: `make scalability`.

## Open
- QoS metrics for the "internet" system are still to be decided.
- Tasks stay `executing` with the `logging` deployer; analysis therefore uses awards (and realised cost from bidder logs), not task completion.

# Welfare analysis rework

The two headline numbers, achieved welfare and welfare under truthful bidding, were biased. See `WELFARE_METRICS.md` for the definitions now used.

| Problem | Fix |
|---|---|
| An award with no bidder `award` log was counted at cost 0 | True cost taken from the `bid` event of the bundle won; awards with no known cost are left out and counted (`checks.unmatched_awards`) |
| Per-task awards of tasks never priced together summed single-task costs as if all started at once | The bidder prices the set again back to back (`combine_singles` with the offers and timeline kept in `PlacedBid`) and logs `combined` and `deadline_miss` |
| The "optimum" always used the combinatorial solver, so truthful bidding and the best allocation were one number | Separate levels: optimum, truthful per solver, achieved, realised, with losses (fragmentation, mechanism, strategic, forecast) that add up |
| A re-auctioned task's value was counted once per round | Replays remove tasks allocated earlier; the optimum is solved over the whole run |
| True costs rounded up to whole units (costs are ~3–40 units) | Solvers get thousandths; welfare is summed from unrounded costs |
| The analysis solver defaulted to brute force | Replays use the house's own solver options; the optimum is an integer program (scipy/HiGHS), since the C library is limited to 64 tasks and slow on chained auctions |
| Realised welfare only covered jobs finished at export | The runner waits up to `drain_s` for won jobs to finish; `welfare.realised_coverage` |
| Utilisation divided by the span across all bidders' dates (years) | Per bidder span |

New:
- `counterfactual.py`: replays and the optimum.
- `aggregate.py` (`make summary`): mean and 95% CI over seeds, paired differences against a baseline.
- `configs/matrix.yaml` and `make_configs.py` (`make matrix`, `make matrix-all`): mechanism × strategy.
- `start_offset_days_per_seed`; `tests/` (`make test`).
- House: `GET /operator/auctions/{id}/bids`, exported by the runner as `bids.json` and checked against the bidder logs.

**Rebuild both images** (house and bidder) before the next cluster run.

# Jetson bidders and a finer price unit

- `seeded_submitter.py`: tasks are submitted at the trace's times again (the wait was commented out, so every run was a burst into one 40-task auction). `generate --price-unit` sets the budgets' unit and records it in the trace (`pricing`); the tasks for a seed do not change with the unit.
- All experiment configs and `matrix.yaml` use Jetson Nano bidders (`Bidder-Simulation/configs/hardware_bidders/jetson_*`; new `jetson_0.10_markup_*` and `jetson_0.10_underbid_*`). **Rebuild the bidder image.**
- `price_unit` (default 1e-9) and `operational_cost_per_min` in the experiment config. The runner passes them to the trace and to every bidder, so budgets and asks share one unit. No change to the house or the VCG library: amounts are int64 throughout. `metrics.json` records `price_unit`.
