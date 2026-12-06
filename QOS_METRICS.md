# Quality of Service (QoS) metrics for the compute auction

## 1. Theory

**Social welfare** says how much value the auction creates in total. It does not say how good the service feels to the people using it. **QoS** metrics describe that experience, for submitters (who want their tasks done) and for providers (the bidders who run them). Mechanism design gives the same split: welfare is the efficiency goal, and QoS covers latency, reliability and fairness, which a welfare number hides.

Two auctions with the same welfare can differ a lot in QoS. One may award in seconds, the other only after three re-queued rounds. One may let a single bidder win everything.

Report **percentiles** (p50, p95, p99) for time-based metrics. Means hide the slow tail, and QoS is mostly about the tail.

### Metrics

| Group | Metric | Definition |
|---|---|---|
| Submitter | Allocation rate | tasks awarded / tasks submitted |
| Submitter | Time-to-award | award time - submit time (includes re-queued rounds) |
| Submitter | Completion rate | tasks finished before their deadline / submitted |
| Submitter | Makespan | finish time - award time |
| Submitter | Expiry / give-up rate | tasks expired, or `UNALLOCATED` after max rounds / submitted |
| Submitter | Surplus | budget - payment, for awarded tasks |
| Provider | Utilisation | busy time / available time per bidder |
| Provider | Utility | payment - true cost per bidder |
| Provider | Fairness | Jain's index over wins or utility: `(sum x)^2 / (n * sum x^2)`, from 1/n (one bidder wins all) to 1 (equal) |
| Provider | Energy per task | grid energy (or cost) used per task, since bidders are energy-aware |
| System | Clearing latency | solver time per auction |
| System | Rounds per task | auction rounds until awarded |
| System | Throughput | tasks cleared per minute under load |

Already in `experiments/analyze.py`: allocation rate, surplus, bidder utility, rounds, status counts. The rest need small additions (below).

## 2. Execution

All inputs already exist in the result directories, so nothing new needs to run on the cluster.

| Metric | Data source | Work needed |
|---|---|---|
| Time-to-award | `tasks.json` and `auctions.json` timestamps (task submit, auction clear) | `analyze.py` only. Check the exact field names in `domain.py`. |
| Rounds, expiry rate | `tasks.json` (`rounds`, `status`) | already partly there |
| Fairness | per-bidder wins and utility in `metrics.json` | compute Jain's index in `analyze.py` |
| Clearing latency | `experiments/scalability.py`; for the live system, a timestamp pair around `house.clear` | scalability exists; live timing needs a log line in the house |
| Utilisation, makespan, completion | bidder `finish` events (`BIDLOG`) | the bidder log has start and finish for won tasks; compute busy time per bidder |
| Energy per task | bidder `bid` / `finish` events | log energy next to cost in `eventlog.py` |
| Throughput | submit a `--burst` trace and measure tasks cleared over time | an extra experiment config with a heavy trace |

Notes:
- Welfare experiments use the `log` deployer, so tasks stay `executing`. Makespan and completion therefore come from the bidders' `finish` events, not from task status.
- Time metrics depend on the simulated clock speed (`--speed`). Always report in simulated seconds and state the speed.
- Run each configuration over several seeds (`make all SEEDS="1 2 3"`) and report the spread, not a single run.

### Suggested order
1. Time-to-award and expiry rate (cheap, directly visible to submitters).
2. Fairness (one function in `analyze.py`).
3. Utilisation and makespan from the bidder logs.
4. Clearing latency and throughput under a `--burst` load experiment.

### Questions to compare across experiments
- Does combinatorial VCG cost submitters more time-to-award than per-task Vickrey, in exchange for higher welfare?
- Do markup bidders lower allocation rate or fairness?
- At what load does clearing latency start to affect time-to-award?

## 3. Implementation status

Implemented in `experiments/analyze.py` and written to `metrics.json` under `qos`; a second table is printed after the welfare table.

| Metric | Key | Notes |
|---|---|---|
| Time-to-award | `time_to_award_s` (n, mean, p50, p95, p99) | House clock: closing time of the winning auction minus task submit time. An upper bound within one tick of the real award. |
| Turnaround | `turnaround_s` | Per task: submit time to the task's own result, on the house's clock (the bidder's simulated time is shifted by the median gap between its bid times and the house's `placed_at`, so it is accurate to about one bidder tick). Within a job, tasks run back to back in the logged order for a time in proportion to their FLOPs. Counts queueing, and is comparable between bundled and per-task runs. Needs `bids.json`. |
| Job runtime | `makespan_s` (table: `job_p95_s`) | Bidder's simulated time, promised finish minus start, per award (job). A bundle is one job, so this is longer for bundled runs by construction; compare `turnaround_s` instead. |
| Queued jobs | `queueing` (awards, of, delay_s) | Won jobs that had to wait for the bidder's other work (they were priced against the same free time), and the wait in simulated seconds. Table: `queued`, the share of awards. |
| Completion rate | `completion_rate` | Tasks with a bidder `finish` event / tasks awarded, at export time. |
| Expiry / give-up rate | `expiry_rate` | `expired` + `unallocated` tasks / submitted. |
| Utilisation | `utilisation` (per bidder) | Promised busy time / the bidder's own simulated span (bidders replay different dates). |
| Fairness | `fairness_wins` | Jain's index over tasks won per bidder (bidders with no wins count as 0). |
| Energy per task | `energy_kwh_per_task`, `grid_kwh_per_task` | Job runtime × the bidder's marginal power (max − idle, from its config and flags in `bidders-values.yaml`). The bidders' own measurement, `energy_kwh_per_task_logged`, misses the start of a job whose award they noticed a tick late, so it is lower, and more so with many small jobs. |
| Green share | `green_share` | 1 − grid / energy as the bidders logged them: the share run on the sites' own surplus. `grid_kwh_per_task` applies it to the runtime-based energy. |
| Throughput | `throughput_tasks_per_min` | Awarded tasks / wall time from first submit to last award. |
| Allocation SLO | `allocation_slo` | The standalone throughput test passes only when exactly 100 tasks are submitted and at least 95 have an actual house allocation timestamp within 300 seconds of submission. |

Run the one-shot test with `make throughput`. It writes `allocation_slo.csv`
with each task's submission time, allocation time, latency, and five-minute
result. The timestamp is recorded when the clearing engine selects winners,
before infrastructure dispatch, so this measures allocation rather than job
execution.

Not implemented: live clearing latency (the house does not record how long `clear` takes; use `make scalability` for solver time). Deadline compliance is not measured because bidders only bid when the estimated finish is before the deadline. Tested on synthetic result files only, not on a cluster run.

## 4. If time is short: what to look at

Compare every configuration on these five, in this order, averaged over seeds:

1. **Efficiency** (`welfare.efficiency` = achieved / optimum) and its loss breakdown (`welfare.losses`, see `WELFARE_METRICS.md`): the headline result, since the project is about welfare. It also corrects for how hard each trace was.
2. **Allocation rate**: tells you quickly if a configuration simply leaves tasks unserved.
3. **Time-to-award p95**: the main cost of the more complex mechanism, as seen by submitters.
4. **Bidder utility and submitter surplus**: who gains from each mechanism or strategy (e.g. markup bidders gain, submitters pay more).
5. **Fairness** (Jain): catches one bidder winning everything.

Skip at first: makespan, energy, utilisation and throughput (they mostly depend on the hardware config, not the auction). Solver speed is already answered by `make scalability`.
