# Welfare metrics

What `analyze.py` writes to `metrics.json` and how each number is computed. The code is in `counterfactual.py`. All amounts are in auction price units; `price_unit` in `metrics.json` gives the currency per unit (the experiment's `price_unit`, default 1e-9; older runs used 1e-6). Compare runs only at the same unit, or convert.

## The two headline numbers

- **Achieved welfare** (`welfare.achieved`): the sum, over the house's actual awards, of task value (the submitter's `max_budget`) less the winner's **true** expected cost.
  - The true cost comes from the winner's BIDLOG `bid` event for the exact bundle it won.
  - Under per-task clearing, a bidder can win a set it never priced together. The bidder then prices the set again, back to back, and logs that cost on its `award` event.
- **Truthful welfare** (`welfare.truthful`): the welfare the *same mechanism* would have reached if every bidder had asked its true cost.
  - Every recorded auction is cleared again, in closing order, with the true costs.
  - A task allocated in an earlier auction is left out of the later ones, so a re-auctioned task counts once.

## Levels and losses

| Level | Key | Computed as |
|---|---|---|
| Optimum | `welfare.optimum` | Best allocation of all logged bundles at true cost over the whole run. Every task at most once; every bidder at most one bundle per auction. Solved exactly as an integer program (scipy/HiGHS). |
| Truthful, combinatorial | `welfare.truthful_comb` | Replay with the combinatorial solver, true costs. |
| Truthful, per task | `welfare.truthful_per_task` | Replay with the per-task solver, true costs. |
| Truthful, this mechanism | `welfare.truthful` | Replay with the run's solver, true costs. |
| Achieved | `welfare.achieved` | Actual awards at true cost. |
| Realised | `welfare.realised` | Achieved, but with the cost actually incurred against the measured surplus for jobs that finished. |

The losses add up exactly to `optimum − realised`:

| Loss | Key | Meaning |
|---|---|---|
| Fragmentation | `welfare.losses.fragmentation` = optimum − truthful_comb | Selling tasks in separate auctions and rounds (auctions clear one after another, never jointly). |
| Mechanism | `welfare.losses.mechanism` = truthful_comb − truthful | The allocation rule. 0 for the combinatorial solver. For per-task it is the cost of ignoring complementarities. It can be **negative**, because auctions clear greedily over time and per-task may award a set no single bundle offered. |
| Strategic | `welfare.losses.strategic` = truthful − achieved | Bidders not asking their true cost (markup, underbid). About 0 for truthful bidders: asks are rounded up to whole units. |
| Scheduling | `welfare.losses.scheduling` | Cost as scheduled less cost as bid, over the jobs that finished. A bidder prices every open auction against the same free time, so a job won alongside others is queued behind them (one job at a time per machine) and can run in a dearer hour or miss its deadline (`late`). From the award event's `scheduled_cost`; 0 for older logs. |
| Forecast | `welfare.losses.forecast` | Realised less scheduled cost, over the jobs that finished. Negative when the bidders' forecasts were pessimistic. |

Ratios:
- `efficiency` = achieved / optimum
- `efficiency_truthful` = truthful / optimum
- `efficiency_realised` = realised / optimum
- `normalised` = achieved / total submitted value (comparable across presets)

`optimum` is per run, from the bundles that run's bidders offered. In a per-task run they only ever offer single tasks,
so its optimum is lower and its `efficiency` can be 1 while a combinatorial run on the same trace does better. When
several runs are analysed together, a comparison table measures each against the best optimum among those on the same
trace (`trace_id`, a hash of trace.json); this is printed only, not written to metrics.json, as it depends on which runs
are compared:
- `gap_vs_best` = best optimum − achieved, `eff_vs_best` = achieved / best optimum
- `cost_vs_min` = true cost / the lowest true cost among them. Budgets are far above costs, so efficiency stays near
  1; with the same tasks sold, the whole welfare gap is in cost, and this shows it
- `welfare.true_cost`: the winners' true cost; `welfare.bundling_gain` = truthful_comb − truthful_per_task, what
  selling bundles is worth on this run's own bids (0 when nobody offered a bundle)

## Ex-post individual rationality

`market.bidder_ir_violations` counts awards paid below the cost **as bid**; truthful bidders under VCG never have any.
`market.bidder_ir_violations_ex_post` (table: `IR_x_post`) counts awards paid below what the job **really** cost the
winner: the realised cost if the job finished, else the cost as scheduled after queueing behind the bidder's other wins
(`ex_post_basis` says how many of each). A bidder prices every open auction against the same free time, so winning
several at once can push a job into dearer hours (the exposure problem); forecast error can do the same. The shortfall
is `bidder_ir_shortfall_ex_post`, and each bidder has its own count under `bidders.<name>.ir_violations_ex_post`.

## Other data points

- **`welfare.lost`**: the value (and count) of tasks never allocated, split by cause:
  - `no_offer`: no bidder offered the task at all (capacity, or deadlines).
  - `unprofitable`: every bundle containing it costs at least its value, so leaving it was right.
  - `capacity`: some bundle was worth running at true cost, but not even the optimum fits it. Each bidder runs at most one bundle (of at most `max_bundle_size` tasks) per auction, so in a large auction most profitable offers are crowded out. This is a limit of the bid language and auction size, not of the solver. Watch it when `grouper_size` is large or tasks arrive in bursts.
  - `misallocated`: the optimum runs the task but the house did not. This is a real allocation loss.
- **`welfare.late`**: per-task awards that the winner cannot finish before a deadline when it runs them back to back (the exposure problem). Their value is still counted in `achieved`.
- **`market`**:
  - `payments`, `submitter_surplus` (value − payments) and `bidder_utility` (payments − true cost). The last two add up to `achieved`.
  - `overpayment_ratio` = payments / winners' true cost. This is VCG's frugality; compare it with pay-as-bid.
  - `submitter_share`.
  - IR violations: `bidder_ir_violations` counts awards paid below true cost (with `bidder_ir_shortfall`, the total amount short); `submitter_ir_violations` counts awards paid above the task value.
- **`bidders.<name>.misreport_gain`**: the bidder's utility from its actual asks, minus its utility had it alone asked its true cost, with the others' asks as recorded. Positive means misreporting paid off.
  - Under exact VCG it should be ≤ 0.
  - Across seeds, `make summary BASELINE=...` also gives the empirical, dynamic version: the paired difference in `bidders.<name>.utility`.
- **`checks`**:
  - `replay_mismatches`: auctions where clearing the logged asks does not reproduce the house's outcome. Must be 0.
  - `house_bid_mismatches`: logged asks vs `bids.json`. Must be 0.
  - `unmatched_awards`: awards with no known true cost, left out of the welfare. Must be 0.
  - `costs_summed_from_singles`: approximations used.

## Limits

- **Every counterfactual is static.** It keeps the auctions as recorded. Under different awards, bidders would have been busy at other times and offered other bundles. The dynamic counterfactual is a real run with truthful bidders on the same seed. Compare runs with `make summary BASELINE=<truthful experiment>`; runs that share a seed share the trace.
- **Lost tasks stay lost.** A task the replay leaves unallocated can only be sold again where the recorded run sold it again.
- **Overlapping commitments are not seen.** A bidder prices each auction against the schedule it has when it bids, so it can commit to overlapping jobs in auctions open at the same time. The true costs logged at bid time do not see this.

## Workflow

```
make matrix                                   # configs/generated/: mechanism x strategy
make matrix-all SEEDS="1 2 3"                 # run all, then the summary against vcg-comb--truthful
make summary BASELINE=vcg-comb--truthful      # results/summary.csv: mean, 95% CI, paired differences
make test                                     # tests of the analysis (no cluster)
```
