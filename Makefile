# Run from this directory. Needs the k3d cluster and the house to be up for `run` (see ../auction-house/Makefile).
HOUSE_RUN = uv run --quiet --project ../auction-house --with pyyaml --with scipy python
THROUGHPUT_RUN = uv run --quiet --project ../auction-house --with pyyaml python
EXP     ?= configs/truthful-baseline.yaml
SEED    ?= 1
RESULTS ?= $(wildcard results/*/seed-*)

SEEDS   ?= 1 2 3
CONFIGS ?= $(wildcard configs/*.yaml)

.PHONY: all run throughput analyze summary xlsx matrix matrix-all test scalability trace

all:           ## make all SEEDS="1 2 3" : every config in configs/ for every seed, then one comparison table
	@for exp in $(CONFIGS); do for seed in $(SEEDS); do \
		echo "=== $$exp seed $$seed"; $(MAKE) --no-print-directory run EXP=$$exp SEED=$$seed || exit 1; \
	done; done
	$(MAKE) --no-print-directory analyze

run:           ## make run EXP=configs/x.yaml SEED=1 : configure, run and analyse one experiment
	$(HOUSE_RUN) run_experiment.py $(EXP) --seed $(SEED)

throughput:    ## run one standalone 100-task, five-bidder allocation SLO test
	$(THROUGHPUT_RUN) throughput_test.py --seed $(SEED) $(THROUGHPUT_ARGS)

analyze:       ## make analyze RESULTS="results/a/seed-1 results/b/seed-1" : metrics and a comparison table
	$(HOUSE_RUN) analyze.py $(RESULTS)

summary:       ## make summary BASELINE=truthful-baseline : mean and 95% CI over seeds, paired differences vs BASELINE
	$(HOUSE_RUN) aggregate.py $(if $(BASELINE),--baseline $(BASELINE))

xlsx:          ## every run in results/ to results/welfare_comparison.xlsx (XLSX_ARGS=--fresh rebuilds it)
	uv run --quiet --with openpyxl python export_xlsx.py $(XLSX_ARGS)

matrix:        ## write configs/generated/*.yaml (mechanism x strategy) from configs/matrix.yaml
	$(HOUSE_RUN) make_configs.py

matrix-all: matrix  ## make matrix-all SEEDS="1 2 3" : every generated config for every seed, then the summary
	$(MAKE) --no-print-directory all CONFIGS="$(sort $(wildcard configs/generated/*.yaml))" SEEDS="$(SEEDS)"
	$(MAKE) --no-print-directory summary BASELINE=vcg-comb--truthful

test:          ## tests of the welfare analysis (no cluster)
	$(HOUSE_RUN) -m pytest -q tests

scalability:   ## time the clearing of synthetic auctions for each solver (no cluster)
	$(HOUSE_RUN) scalability.py

trace:         ## make trace PRESET=light SEED=1 PRICE_UNIT=1e-9 : write a task trace only
	python3 ../sudoku-solver/seeded_submitter.py generate --seed $(SEED) --preset $(or $(PRESET),light) --price-unit $(or $(PRICE_UNIT),1e-9) --out traces/$(or $(PRESET),light)-seed$(SEED)-unit$(or $(PRICE_UNIT),1e-9).json
