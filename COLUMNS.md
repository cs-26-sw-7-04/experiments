# The columns of `make analyze`

`make analyze RESULTS="results/a/seed-1 results/b/seed-1"` prints four tables, one row per run. This file says how
every column is computed (in `analyze.py` and `counterfactual.py`) and what it shows. `WELFARE_METRICS.md` and
`QOS_METRICS.md` give the background; every column also has a fuller key in the run's `metrics.json`, named below.

## Inputs and words used below

Each run directory holds what `run_experiment.py` saved:

| File | From | Holds |
|---|---|---|
| `tasks.json` | house | every task: `max_budget`, `submitted_at`, `status`, winner (`bidder_id`), `auction_id` |
| `auctions.json` | house | every auction: its tasks, `closes_at`, and the outcome (awards with payments) |
| `bids.json` | house | every sealed bid as the house stored it, with `placed_at` |
| `bidders/<name>.jsonl` | bidder logs | `bid`, `award` and `finish` events (below) |
| `bidders-values.yaml` | deployment | each bidder's flags, including `--config` |
| `trace.json`, `experiment.yaml` | experiment | the task trace and the house settings |

The bidder events:

- **`bid`**: every bundle offered in an auction, with its `ask` (what the house saw) and `true_cost` (the bidder's
  expected cost, in price units, before any markup).
- **`award`**: a job taken on: its `tasks` (in run order), `payment`, `true_cost` (the cost as bid),
  `scheduled_cost` (the cost after queueing behind the bidder's other wins), `delay_s`, `sim_start`/`sim_finish` and
  `deadline_miss`.
- **`finish`**: a job done: `realised_cost` (measured grid import plus operational cost), `energy_kwh`, `grid_kwh`.

Words used throughout:

- **Value** of a task: its `max_budget`. The submitter's willingness to pay is used as the value of running it.
- **True cost** of an award: from the winner's `bid` event for exactly the tasks won. If the bidder never offered
  that set (a per-task house can award several singles together), it comes from the `award` event, where the bidder
  priced the set again. Failing both, it is the sum of its single-task offers. An award with none of these is
  *unmatched*: it is left out, never counted as free.
- **Welfare** of a set of awards: Σ value of the tasks − Σ true cost. Payments are transfers, so they cancel out.
- **Replay**: clearing every recorded auction again offline, in closing order, with the bundles the bidders logged.
  A task allocated in an earlier auction is left out of later ones, so a re-auctioned task counts once.
- All amounts are in auction **price units**. `metrics.json` has the currency per unit as `price_unit`.
- **p95**: the nearest-rank 95th percentile. `metrics.json` also has n, mean, p50 and p99.

---

## 1. Welfare (price units)

The welfare levels, from best possible to what actually happened. Each step down is one kind of loss:

```
optimum ─frag→ truthful_comb ─mech→ truthful ─strat→ achieved ─sched→ ─fcast→ realised
```

So `loss_frag + loss_mech + loss_strat + loss_sched + loss_fcast = optimum − realised`, exactly.

| Column | Calculation | What it shows |
|---|---|---|
| `alloc_rate` | tasks with a winner (`bidder_id` set in `tasks.json`) / tasks submitted | Share of tasks the market placed at all. |
| `optimum` | The best welfare the **logged** bundles allow over the whole run, at true cost. It is solved exactly as a set-packing integer program (HiGHS via scipy): pick bundles to maximise Σ(value − true cost), with each task in at most one picked bundle across all its auctions, and each bidder at most one bundle per auction (bids are XOR). Auctions that share no task are solved separately. | The upper bound **for this run**. It only knows the bundles this run's bidders offered. A per-task run's bidders only offer singles, so its optimum can be lower than a combinatorial run's on the same trace (see table 2). |
| `truthful` | Replay with the run's own solver, every bidder asking its true cost. | The welfare this mechanism would reach if everyone bid truthfully. |
| `achieved` | The house's actual awards, valued at the winners' true cost (as bid). | What the mechanism actually allocated, before execution. |
| `realised` | `achieved − loss_sched − loss_fcast` | Welfare after the jobs ran: queueing and forecast error included. |
| `efficiency` | `achieved / optimum` | How much of this run's own optimum was reached. 1.000 means nothing was lost **relative to the bids this run saw**. Budgets are far above costs here, so this stays near 1. Use table 2 to compare runs. |
| `loss_frag` | `optimum − truthful_comb`, where `truthful_comb` is a replay with the combinatorial solver at true cost | Fragmentation: welfare lost by selling tasks in separate auctions and rounds, instead of all at once. |
| `loss_mech` | `truthful_comb − truthful` | Mechanism: what this run's allocation rule loses against the combinatorial one, on the same truthful bids. Always 0 for a combinatorial run. It can be negative for per-task, because auctions clear one after another. |
| `loss_strat` | `truthful − achieved` | Strategic: welfare lost because bidders did not ask their true cost (markups, underbids). 0 when everyone is truthful. |
| `loss_sched` | Over jobs with a `finish` event: Σ(`scheduled_cost` − true cost as bid). Without `scheduled_cost` (older logs), the job ran as bid and contributes 0. | Scheduling (exposure): a bidder prices every open auction against the same free time, so a job won alongside others is queued behind them and can run in a dearer hour. This is the welfare that queueing cost. |
| `loss_fcast` | Over jobs with a `finish` event: Σ(`realised_cost` − `scheduled_cost`) | Forecast: realised cost (measured against the real surplus) minus the cost expected when the job was scheduled. Negative when forecasts were pessimistic. |
| `lost_capacity` | The value of unallocated tasks that some bundle could profitably have run (value > true cost) but that not even the optimum allocates | Value lost to the bid language and auction size: each bidder can win at most one bundle (of at most `max_bundle_size` tasks) per auction, so in a large auction profitable offers are crowded out. |
| `lost_misalloc` | The value of unallocated tasks that the optimum **does** allocate | A real allocation loss: the house left a task unsold that it should have sold. |

`metrics.json` (`welfare.lost`) also splits unallocated value into `no_offer` (no bidder offered the task) and
`unprofitable` (every offer cost at least the task's value, so not running it was right).

## 2. Against the best of these runs on the same trace

Printed when runs are analysed together, and **not** written to `metrics.json`, because it depends on which runs are
compared. Runs are grouped by `trace_id`; each is compared only with the others in its group.

| Column | Calculation | What it shows |
|---|---|---|
| `trace` | The first 8 characters of a SHA-256 of `trace.json` (or of the sorted task values, if there is no trace file) | Which task trace the run replayed. Only runs with the same `trace` are compared. |
| `optimum` | As in table 1 | This run's own upper bound. |
| `best_optimum` | The highest `optimum` among the compared runs on the same trace | The common yardstick: the most any of these mechanisms' bids showed to be possible. |
| `achieved` | As in table 1 | |
| `gap_vs_best` | `best_optimum − achieved` | Welfare this run left on the table, compared with the best run. For per-task against combinatorial, this is the value of bundling that per-task cannot capture. |
| `eff_vs_best` | `achieved / best_optimum` | Efficiency on the common yardstick. Printed with 6 decimals when just below 1. |
| `true_cost` | Σ true cost of the run's awards (`welfare.true_cost`) | What running the allocated tasks costs. When the same tasks are sold, value is fixed, so this is the only part of welfare that differs between runs. |
| `cost_vs_min` | `true_cost / ` the lowest `true_cost` among the compared runs on the same trace | Cost relative to the cheapest run: 1.328 means 32.8% more. Only meaningful when the runs sold the same tasks (check `alloc_rate`). |
| `bundling_gain` | `truthful_comb − truthful_per_task` on this run's own logs (`welfare.bundling_gain`) | What selling bundles is worth on the bids this run saw. 0 when nobody offered a bundle, as in a per-task run. |

## 3. Payments and checks

| Column | Calculation | What it shows |
|---|---|---|
| `payments` | Σ payment over the house's awards | What submitters paid in total. |
| `sub_surplus` | Σ value of the allocated tasks − `payments` | What submitters kept: value minus price. |
| `bid_utility` | `payments − ` Σ true cost (as bid) | Bidders' total profit. Under VCG this is the information rent, which grows when bidders are pivotal (no close substitute). |
| `overpay` | `payments / ` Σ true cost (as bid) | Payment per unit of true cost. 1.0 means bidders were paid exactly their cost. |
| `bidder_IR_x` | The number of awards with payment < true cost **as bid** | Individual rationality as the mechanism sees it. A truthful bidder under VCG never has one; a non-zero count means a bidder underbid. |
| `IR_x_post` | The number of awards with payment < what the job **really** cost: the `realised_cost` if it finished, otherwise the `scheduled_cost`, otherwise the true cost as bid | Ex-post individual rationality: bidders who lost money after the fact, through queueing (exposure) or forecast error. `metrics.json` also has the shortfall (`bidder_ir_shortfall_ex_post`), how many awards used each cost basis (`ex_post_basis`), and a count per bidder. |
| `late_tasks` | Tasks in awards whose `award` event has `deadline_miss`: set when running the job, as scheduled, finishes any of its tasks after its deadline | Deadlines broken, mostly by queueing behind other wins, or by a per-task award of tasks never priced together. |
| `unmatched` | The number of awards with no known true cost (see "True cost" above) | Should be 0. Unmatched awards are left out of all welfare numbers. |
| `replay_x` | The number of auctions where clearing the logged asks again with the house's mechanism does not give the recorded awards and payments | Should be 0. It checks that the bidder logs hold exactly what the house cleared, so the counterfactuals rest on the same data. |
| `coverage` | Awards with a matching `finish` event / all awards | Share of jobs whose realised cost is known. Below 1, `realised`, `loss_sched` and `loss_fcast` cover only the finished part. |

## 4. Quality of service

Times on the house's clock are real seconds. Times from the bidders are in their simulated time, which runs at
wall-clock speed but on another date.

| Column | Calculation | What it shows |
|---|---|---|
| `award_p95_s` | Per allocated task: `closes_at` of the auction that awarded it − its `submitted_at` (house clock) | How long a submitter waits for a winner. Dominated by the bidding window and the grouper filling an auction. |
| `turnaround_p95_s` | Per finished task, on the house clock: when the task's own result is ready − its `submitted_at`. A job runs its tasks back to back in logged order, each for a share of the job's runtime proportional to its FLOPs, so a task inside a bundle is ready before the whole job is. The bidder's simulated time is converted to the house clock by adding that bidder's offset: the median of (`placed_at` of each bid in `bids.json` − `sim_time` of the same `bid` event). Needs `bids.json`. | The submitter's real wait, from submission to result, including the auction and any queueing behind the winner's other work. It is comparable between bundled and per-task runs. Accurate to about one bidder tick (5 s). |
| `job_p95_s` | Per award (job): `sim_finish − sim_start` from the `award` event (`qos.makespan_s`) | How long one job runs. A bundle is one job, so this is longer for bundled runs by construction. Use `turnaround` to compare mechanisms. |
| `queued` | Awards with `delay_s > 0` / all awards (`qos.queueing`; it also has the delays) | Share of won jobs that had to wait for the bidder's other work. This is the exposure problem: high when one bidder wins many simultaneous auctions. |
| `completion` | Tasks in `finish` events / tasks in `award` events | Share of taken-on tasks whose job had finished when the run was exported. |
| `expiry` | Tasks with status `expired` or `unallocated` / tasks submitted | Share of submitted tasks the market gave up on. |
| `fairness` | Jain's index over the number of tasks each bidder won (from `award` events; bidders with no wins count as 0): (Σx)² / (n · Σx²) | 1 when every bidder wins the same, 1/n when one bidder wins everything (0.25 with four bidders). |
| `kwh/task` | Σ over finished jobs of runtime (h) × the bidder's marginal power (kW) / finished tasks. Marginal power = (`compute_max_power − compute_idle_power`) / 1000, read from the bidder's `--config` file in `Bidder-Simulation/` with its flags in `bidders-values.yaml` overriding it (defaults 10 W and 2 W). A bidder whose config cannot be read keeps its logged energy. | Energy per task. Computed from runtime because the bidders' own measurement (kept as `qos.energy_kwh_per_task_logged`) missed the start of jobs whose award they noticed a tick late, in logs from before jobs were queued. |
| `green_share` | 1 − Σ `grid_kwh` / Σ `energy_kwh` over `finish` events (as logged) | Share of task energy that came from the sites' own surplus rather than the grid. `qos.grid_kwh_per_task` applies this share to the runtime-based energy. |
| `tasks/min` | Allocated tasks / (the last award's `closes_at` − the first `submitted_at`) in minutes | Throughput of the market. Mostly set by how fast the trace submits tasks. |

## Reading the tables together

- **Every task sold in both runs?** Check `alloc_rate`. If so, value is the same, and the welfare difference is all
  in `true_cost` (table 2).
- **Which mechanism allocates better?** Use `gap_vs_best` and `cost_vs_min`, not `efficiency`: efficiency compares
  each run with its own bids.
- **Who gains from the gain?** Compare `sub_surplus` (submitters) and `bid_utility` (bidders).
- **Are truthful bidders safe in practice?** `bidder_IR_x` should be 0 for truthful bidders. A non-zero
  `IR_x_post` with `queued` > 0 is the exposure problem: the cost of pricing many simultaneous auctions against the
  same free time.
- **Is the data sound?** `unmatched` and `replay_x` should be 0. With `coverage` below 1, the realised numbers are
  partial.
