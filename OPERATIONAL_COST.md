# Operational cost

Every experiment config sets `operational_cost_per_min: 9.5e-5`: the bidders' cost per minute of runtime for everything
that is not electricity, in currency. `run_experiment.py` passes it to each bidder as `--operational-cost` in price
units (`9.5e-5 / price_unit`, so 95 000 units per minute at `price_unit: 1e-9`). A job's true cost is then

    cost = grid_kwh x import price  +  operational_cost_per_min x runtime_min      (x the bundle synergy, if any)

## The formula

The operational cost is the hardware's purchase price spread over the minutes it can run in its lifetime:

    operational_cost_per_min = hardware price / (lifetime in years x minutes per year x utilisation)
                             = 150 / (3 x 525 960 x 1.0)
                             = 9.5e-5 per minute

| Input | Value | Why |
|---|---|---|
| Hardware price | 150 | A Jetson Nano developer kit with power supply and storage (the bidders' hardware) |
| Lifetime | 3 years | A typical depreciation period for computing equipment |
| Minutes per year | 525 960 | 365.25 days x 24 h x 60 min |
| Utilisation | 1.0 | Running tasks all the time. This makes it a **lower bound**: a device busy half the time has to earn its price back in half the minutes, which doubles the cost per minute |

Maintenance, network and space are left out, which also makes this a lower bound.

## How it compares with electricity and budgets

All per minute of runtime on the reference Jetson (8 W marginal power, max 10 W less idle 2 W):

| | Calculation | Per minute |
|---|---|---|
| Grid electricity | 0.008 kW x 1/60 h x 0.30 per kWh | 4.0e-5 |
| Operational cost | as above | 9.5e-5 |
| Cost on solar surplus (energy free) | operational only | 9.5e-5 |
| Cost on the grid | electricity + operational | 1.35e-4 |
| Task budget | 2-3 x grid electricity (`budget_factor` in `seeded_submitter.py`) | 8.0e-5 - 1.2e-4 |

So the budget is 0.84-1.26 x the cost of running a task alone on surplus, and always below the cost of running it on
the grid. On the `light` traces for seeds 1-3 (30 tasks each), 17, 21 and 21 tasks are worth running alone on surplus,
and none on the grid.

## What this changes

- **Budgets bind.** A task is sold only when some bidder can run it below its budget, so `alloc_rate` drops below 1 and
  `lost_value` separates `unprofitable` tasks from `capacity` and `misallocated` ones. Unsold tasks are put up again in
  later rounds until their deadline.
- **Bundles can make tasks worth running.** With `--bundle-synergy`, a task too expensive to run alone can be profitable
  inside a discounted bundle. A combinatorial auction can sell it, per-task auctions cannot, so the mechanisms differ in
  `alloc_rate` as well as in cost.
- **Grid bidders drop out.** alice, who runs on the grid, costs more than any budget, so she wins nothing. The
  alternative to a pivotal surplus bidder is then leaving tasks unsold rather than alice's high asks, and VCG payments
  are capped at the budgets of the tasks won.
- **Energy is a smaller share of cost.** The operational cost is the same for every bidder on the same hardware, so
  bidders now differ only by grid import and synergy. Surplus saves about 30% of the cost of a job, rather than almost
  all of it.
- **Prices are fine-grained.** Asks are thousands of units, so rounding each ask up to a whole unit no longer matters.

Results from before this change (operational cost 1e-7, about 400 times below electricity) are not comparable with
results after it, even on the same trace.

## Changing it

- **A device that is idle part of the time:** divide by the utilisation, for example 50% gives 1.9e-4, and then almost
  no task is worth running at the current budgets.
- **Cheaper or longer-lived hardware:** for example 5 years gives 5.7e-5, and then every task is worth running on
  surplus and some on the grid.
- To keep the same share of tasks worth running with a different operational cost, scale `budget_factor` in
  `seeded_submitter.py` by the same amount.
