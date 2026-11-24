# Run from this directory. Needs the k3d cluster and the house to be up for `run` (see ../auction-house/Makefile).
HOUSE_RUN = uv run --quiet --project ../auction-house --with pyyaml python
EXP     ?= configs/truthful-baseline.yaml
SEED    ?= 1
RESULTS ?= $(wildcard results/*/seed-*)

SEEDS   ?= 1 2 3
CONFIGS ?= $(wildcard configs/*.yaml)

.PHONY: all run analyze scalability trace

all:           ## make all SEEDS="1 2 3" : every config in configs/ for every seed, then one comparison table
	@for exp in $(CONFIGS); do for seed in $(SEEDS); do \
		echo "=== $$exp seed $$seed"; $(MAKE) --no-print-directory run EXP=$$exp SEED=$$seed || exit 1; \
	done; done
	$(MAKE) --no-print-directory analyze

run:           ## make run EXP=configs/x.yaml SEED=1 : configure, run and analyse one experiment
	$(HOUSE_RUN) run_experiment.py $(EXP) --seed $(SEED)

analyze:       ## make analyze RESULTS="results/a/seed-1 results/b/seed-1" : metrics and a comparison table
	$(HOUSE_RUN) analyze.py $(RESULTS)

scalability:   ## time the clearing of synthetic auctions for each solver (no cluster)
	$(HOUSE_RUN) scalability.py

trace:         ## make trace PRESET=light SEED=1 : write a task trace only
	python3 ../sudoku-solver-alignment/seeded_submitter.py generate --seed $(SEED) --preset $(or $(PRESET),light) --out traces/$(or $(PRESET),light)-seed$(SEED).json
