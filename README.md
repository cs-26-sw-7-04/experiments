# Experiments

## Standalone allocation throughput test

From the `experiments/` directory, prepare the five-node cluster and images
once, then run the test:

```bash
make -C ../auction-house cluster-create
make -C ../auction-house deploy-up
make -C ../Bidder-Simulation build
make throughput
```

This is one run, not a seed sweep. It deploys five bidders using the same
truthful Mexico data/configuration and start time, submits 10,000 tasks on a
linear ramp from 0.5 to 2 tasks/second (about 2 hours 13 minutes), and groups
them into consecutive cohorts of 100 submitted tasks. Every cohort must
have at least 95 tasks allocated within 300 seconds of their individual
submission times. It keeps submitting while a cohort's 300-second window is
being observed, then stops on the first confirmed failure. The results report
the failing cohort's submission rate, the recent rate when it stopped, and the
highest passing cohort rate.
The throughput config doubles each trace task's budget: the trace preset bases
budgets on electricity cost, while bidder asks also include operating costs.
This removes an avoidable budget cap without hiding failures caused by bidder
capacity or task deadlines; it does not guarantee every task is allocatable.
The test measures allocation, not task execution, and exits nonzero if any
cohort fails.

Results are written to `results/throughput-five-identical/seed-1/`:
`metrics.json` contains the overall and per-cohort pass/fail summaries, and
`allocation_slo.csv` contains per-task timestamps, latency, and cohort number.
To preserve earlier output, rerunning requires a different `SEED` or
`THROUGHPUT_ARGS=--overwrite`. The default seed is 1; you do not need to
configure or run a seed sweep.

The test restarts the house with automatic auctions and the logging deployer,
which clears its in-memory state, and replaces the `bidders` Helm release.
Run it only against a disposable development cluster, not a cluster with live
workloads or data.
