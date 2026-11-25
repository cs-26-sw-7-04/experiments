"""Counterfactual welfare for one experiment run, computed offline from what the run recorded.

The house only sees asks. Each bidder logs its true cost next to every bundle it asks for (BIDLOG `bid` events), so
every recorded auction can be cleared again with other prices or another mechanism:

  replay(run, mechanism, truthful=...)  clear every auction again, in closing order. A task allocated in an earlier
                                        auction is left out of the later ones, so a re-auctioned task counts once.
                                        `truthful` names the bidders whose true cost is used instead of their ask.
  optimum(run)                          the best welfare the logged bundles allow over the whole run: every task at
                                        most once, every bidder at most one bundle per auction. The upper bound.
  achieved(run)                         the awards the house actually made, priced at the winners' true costs.

All of these are static: they keep the auctions as they were recorded. In a truthful world earlier awards would also
change which bundles bidders could offer later (they would be busy at other times); only a real run with truthful
bidders on the same seed shows that.

Values and prices go to the solvers in thousandths (`SCALE`), so true costs are not rounded to whole units. Welfare
is always summed from the unrounded values and true costs.
"""
import json
import uuid
from collections import defaultdict
from collections.abc import Collection
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path

import yaml

from auction_house import components, plugins  # noqa: F401 (importing components registers the solvers)
from auction_house.domain import Bid, BundleBid

SCALE = 1000
EPOCH = datetime(2000, 1, 1, tzinfo=timezone.utc)


# --- what a run recorded ------------------------------------------------------------------------------------------

@dataclass(frozen=True)
class Offer:
    """One bundle a bidder offered: its ask (what the house saw) and its true expected cost (from the bidder's log)."""
    tasks: frozenset[str]
    ask: int
    true_cost: float


@dataclass
class AuctionRecord:
    auction_id: str
    closes_at: datetime
    task_ids: tuple[str, ...]
    outcome: dict | None
    bids: dict[str, list[Offer]]  # bidder -> the bundles it offered in this auction


@dataclass
class Run:
    values: dict[str, int]                # task -> budget (its value), for every submitted task
    auctions: list[AuctionRecord]         # in closing order
    events: dict[str, list[dict]]         # bidder -> its BIDLOG events
    house: dict = field(default_factory=dict)  # the experiment's house settings
    house_bids: list[dict] | None = None  # the bids as the house stored them (bids.json), if exported

    @property
    def bidders(self) -> list[str]:
        return sorted(self.events)


def parse_time(text: str) -> datetime:
    return datetime.fromisoformat(text.replace("Z", "+00:00"))


def read_events(directory: Path) -> dict[str, list[dict]]:
    return {
        path.stem: [json.loads(line) for line in path.read_text().splitlines() if line.strip()]
        for path in sorted((directory / "bidders").glob("*.jsonl"))
    }


def load_run(directory: Path) -> Run:
    """Read what run_experiment.py saved in `directory`."""
    auctions = json.loads((directory / "auctions.json").read_text())
    tasks = json.loads((directory / "tasks.json").read_text())
    events = read_events(directory)
    experiment = directory / "experiment.yaml"
    house = (yaml.safe_load(experiment.read_text()) or {}).get("house", {}) if experiment.exists() else {}
    bids_file = directory / "bids.json"

    offered: dict[str, dict[str, list[Offer]]] = defaultdict(dict)
    for bidder, evs in events.items():
        for e in evs:
            if e["event"] == "bid":  # a later bid on the same auction replaces the earlier one, as in the house
                offered[e["auction_id"]][bidder] = [
                    Offer(frozenset(b["tasks"]), int(b["ask"]), float(b["true_cost"])) for b in e["bundles"]]

    records = [AuctionRecord(a["auction_id"], parse_time(a["closes_at"]), tuple(a["task_ids"]), a.get("outcome"),
                             offered.get(a["auction_id"], {}))
               for a in auctions]
    records.sort(key=lambda r: r.closes_at)
    return Run(values={t["task_id"]: t["spec"]["max_budget"] for t in tasks}, auctions=records, events=events,
               house=house, house_bids=json.loads(bids_file.read_text()) if bids_file.exists() else None)


# --- mechanisms ---------------------------------------------------------------------------------------------------

@dataclass(frozen=True)
class Mechanism:
    """A clearing engine and the solver it allocates with, as the house would be configured."""
    engine: str = "vcg"
    solver: str = "vcg_combinatorial"
    options: tuple[tuple[str, object], ...] = ()

    def build(self):
        solver = plugins.solvers.create(plugins.ComponentSpec(name=self.solver, options=dict(self.options)))
        return plugins.engines.create(plugins.ComponentSpec(name=self.engine), solver=solver)

    def allocation_only(self) -> "Mechanism":
        """The same allocation without VCG's extra solve per winner. For welfare, which does not depend on payments."""
        return Mechanism("pay-as-bid", self.solver, self.options)

    @property
    def label(self) -> str:
        return f"{self.engine}/{self.solver}"


COMBINATORIAL = Mechanism("vcg", "vcg_combinatorial", (("algorithm", 1),))  # branch and bound: exact and fast
PER_TASK = Mechanism("vcg", "per-task")


def house_mechanism(house: dict) -> Mechanism:
    """The mechanism the experiment's house ran, with run_experiment.py's defaults."""
    solver = house.get("solver", "vcg_combinatorial")
    options = house.get("solver_options", {"algorithm": 3} if solver == "vcg_combinatorial" else {})
    return Mechanism(house.get("engine", "vcg"), solver, tuple(sorted(options.items())))


# --- clearing again -----------------------------------------------------------------------------------------------

@dataclass(frozen=True)
class Award:
    auction_id: str
    bidder: str
    tasks: frozenset[str]
    payment: float      # price units
    true_cost: float    # price units, expected at bid time
    value: int
    source: str         # where the true cost comes from: bid | award | singles (see `true_cost_of`)
    late: bool = False  # the bidder found it cannot run the tasks in time (per-task awards only)

    @property
    def welfare(self) -> float:
        return self.value - self.true_cost


@dataclass
class Allocation:
    awards: list[Award]

    @property
    def welfare(self) -> float:
        return sum(a.welfare for a in self.awards)

    @property
    def tasks(self) -> set[str]:
        return {t for a in self.awards for t in a.tasks}

    def utility(self, bidder: str) -> float:
        return sum(a.payment - a.true_cost for a in self.awards if a.bidder == bidder)

    def count(self, source: str) -> int:
        return sum(1 for a in self.awards if a.source == source)


def true_cost_of(offers: list[Offer], tasks: frozenset[str]) -> tuple[float, str] | None:
    """The bidder's true cost for `tasks`: of the bundle it offered for exactly these tasks, else the sum of its
    single-task offers (a per-task award of tasks never priced together; the sum ignores that they run back to back)."""
    by_tasks = {o.tasks: o for o in offers}
    if tasks in by_tasks:
        return by_tasks[tasks].true_cost, "bid"
    singles = [by_tasks.get(frozenset([t])) for t in tasks]
    if all(singles):
        return sum(o.true_cost for o in singles), "singles"
    return None


def _bid(auction_id: str, bidder: str, offers: list[Offer], truthful: bool) -> Bid:
    price = (lambda o: max(0, round(o.true_cost * SCALE))) if truthful else (lambda o: o.ask * SCALE)
    return Bid(auction_id=uuid.UUID(auction_id), bidder_id=bidder, placed_at=EPOCH,
               bundles=tuple(BundleBid(tasks=frozenset(map(uuid.UUID, o.tasks)), price=price(o)) for o in offers))


def clear_auction(run: Run, auction: AuctionRecord, engine, tasks: Collection[str], truthful: Collection[str]) -> list[Award]:
    """Clear one recorded auction on `tasks` (a subset of its tasks) with `engine`."""
    if not tasks or not auction.bids:
        return []
    values = {uuid.UUID(t): run.values[t] * SCALE for t in tasks}
    bids = [_bid(auction.auction_id, bidder, offers, bidder in truthful) for bidder, offers in sorted(auction.bids.items())]
    outcome = engine.clear(values, bids)
    awards = []
    for award in outcome.awards:
        won = frozenset(map(str, award.task_ids))
        cost, source = true_cost_of(auction.bids[award.bidder_id], won)
        awards.append(Award(auction.auction_id, award.bidder_id, won, award.payment / SCALE, cost,
                            sum(run.values[t] for t in won), source))
    return awards


def replay(run: Run, mechanism: Mechanism, truthful: Collection[str] = ()) -> Allocation:
    """Clear every recorded auction again with `mechanism`, in closing order. Bidders in `truthful` ask their true
    cost, the others what they asked in the run. Tasks allocated in an earlier auction are left out of later ones."""
    engine = mechanism.build()
    allocated: set[str] = set()
    awards: list[Award] = []
    for auction in run.auctions:
        won = clear_auction(run, auction, engine, [t for t in auction.task_ids if t not in allocated], truthful)
        allocated.update(t for a in won for t in a.tasks)
        awards.extend(won)
    return Allocation(awards)


def replay_mismatches(run: Run, mechanism: Mechanism) -> int:
    """Auctions where clearing the logged asks with the house's mechanism does not give the house's recorded awards.

    0 means the bidder logs hold exactly what the house cleared. Each auction is cleared on its own recorded tasks."""
    engine = mechanism.build()
    mismatches = 0
    for auction in run.auctions:
        if not auction.outcome:
            continue
        recorded = sorted((a["bidder_id"], tuple(sorted(a["task_ids"])), a["payment"]) for a in auction.outcome["awards"])
        again = sorted((a.bidder, tuple(sorted(a.tasks)), round(a.payment))
                       for a in clear_auction(run, auction, engine, auction.task_ids, truthful=()))
        mismatches += recorded != again
    return mismatches


def house_bid_mismatches(run: Run) -> int | None:
    """Bids where the house's stored bundles differ from the asks the bidder logged. None without bids.json."""
    if run.house_bids is None:
        return None
    logged = {(a.auction_id, bidder): {(o.tasks, o.ask) for o in offers}
              for a in run.auctions for bidder, offers in a.bids.items()}
    stored = {(b["auction_id"], b["bidder_id"]): {(frozenset(x["tasks"]), x["price"]) for x in b["bundles"]}
              for b in run.house_bids}
    return sum(logged.get(key) != stored.get(key) for key in logged.keys() | stored.keys())


# --- the bounds ---------------------------------------------------------------------------------------------------

def _components(auctions: list[AuctionRecord]) -> list[list[AuctionRecord]]:
    """Auctions linked by a shared (re-auctioned) task, grouped together. Different groups share no task."""
    parent = list(range(len(auctions)))

    def root(i: int) -> int:
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    first: dict[str, int] = {}
    for i, auction in enumerate(auctions):
        for task in auction.task_ids:
            if task in first:
                parent[root(i)] = root(first[task])
            else:
                first[task] = i
    groups: dict[int, list[AuctionRecord]] = defaultdict(list)
    for i, auction in enumerate(auctions):
        groups[root(i)].append(auction)
    return list(groups.values())


def optimum(run: Run) -> Allocation:
    """The best allocation of the logged bundles at true cost over the whole run.

    A weighted set packing, solved exactly as an integer program (HiGHS, through scipy): pick bundles to maximise the
    sum of value less true cost, with every task in at most one picked bundle across all the auctions it was in, and
    every bidder at most one bundle per auction (its bids are XOR). Auctions that share no task are solved separately.
    The house's C solver is not used here: it is limited to 64 tasks, and a run's re-auctioned tasks can chain many
    auctions into one larger problem."""
    import numpy as np
    from scipy.optimize import Bounds, LinearConstraint, milp
    from scipy.sparse import coo_array

    awards: list[Award] = []
    for group in _components(run.auctions):
        # Only bundles that add welfare can be in an optimum (picking nothing is always allowed)
        candidates = [(a.auction_id, bidder, o, sum(run.values[t] for t in o.tasks))
                      for a in group for bidder, offers in a.bids.items() for o in offers]
        candidates = [c for c in candidates if c[3] - c[2].true_cost > 0]
        if not candidates:
            continue
        rows: dict[object, int] = {}  # one row per task, and one per (bidder, auction)
        entries = [(rows.setdefault(key, len(rows)), j)
                   for j, (auction_id, bidder, o, _) in enumerate(candidates)
                   for key in [*o.tasks, (bidder, auction_id)]]
        r, c = zip(*entries)
        matrix = coo_array((np.ones(len(entries)), (r, c)), shape=(len(rows), len(candidates))).tocsr()
        gain = np.array([value - o.true_cost for _, _, o, value in candidates])
        result = milp(-gain, constraints=LinearConstraint(matrix, -np.inf, 1), integrality=np.ones(len(candidates)),
                      bounds=Bounds(0, 1))
        if not result.success:
            raise RuntimeError(f"the optimum could not be solved: {result.message}")
        for j in np.flatnonzero(result.x > 0.5):
            auction_id, bidder, o, value = candidates[j]
            awards.append(Award(auction_id, bidder, o.tasks, 0.0, o.true_cost, value, "bid"))
    return Allocation(awards)


def achieved(run: Run) -> tuple[Allocation, list[dict]]:
    """The house's actual awards at the winners' true costs, and the awards whose true cost is unknown.

    The true cost comes from the winner's `bid` event when it offered exactly the tasks it won. A per-task house can
    award tasks never offered together; the bidder then prices the set again when it takes it on, back to back, and
    logs that cost on its `award` event. An award with neither is left out of the welfare (and returned), never
    counted as free."""
    award_events = {(bidder, e["auction_id"], frozenset(e["tasks"])): e
                    for bidder, evs in run.events.items() for e in evs if e["event"] == "award"}
    awards, unmatched = [], []
    for auction in run.auctions:
        for award in (auction.outcome or {}).get("awards", []):
            bidder, won = award["bidder_id"], frozenset(award["task_ids"])
            event = award_events.get((bidder, auction.auction_id, won))
            offers = auction.bids.get(bidder, [])
            by_tasks = {o.tasks: o for o in offers}
            if won in by_tasks:
                cost, source = by_tasks[won].true_cost, "bid"
            elif event is not None:
                cost, source = float(event["true_cost"]), "award"
            elif (summed := true_cost_of(offers, won)) is not None:
                cost, source = summed
            else:
                unmatched.append({"auction_id": auction.auction_id, **award})
                continue
            awards.append(Award(auction.auction_id, bidder, won, float(award["payment"]), cost,
                                sum(run.values[t] for t in won), source, bool(event and event.get("deadline_miss"))))
    return Allocation(awards), unmatched


# --- what was lost ------------------------------------------------------------------------------------------------

def lost_value(run: Run, allocated: set[str], best_tasks: set[str]) -> dict:
    """The value of tasks never allocated, by why. `best_tasks` are the tasks the optimum allocates.
      no_offer       no bidder offered any bundle with the task (no capacity, or no way to meet the deadline)
      unprofitable   offered, but every bundle with it costs at least the value of its tasks: right not to run it
      capacity       some bundle with it was worth running, but not even the optimum can fit it: each bidder runs at
                     most one bundle (of at most `max_bundle_size` tasks) per auction, so in a large auction most
                     profitable offers are crowded out. A limit of the bid language and the auction size.
      misallocated   the optimum runs it, the house did not: a real allocation loss
    """
    best: dict[str, float] = {}  # task -> the most any bundle with it would add to welfare at true cost
    for auction in run.auctions:
        for offers in auction.bids.values():
            for o in offers:
                gain = sum(run.values[t] for t in o.tasks) - o.true_cost
                for t in o.tasks:
                    best[t] = max(best.get(t, gain), gain)
    lost = {"no_offer": 0, "unprofitable": 0, "capacity": 0, "misallocated": 0}
    count = dict.fromkeys(lost, 0)
    for task, value in run.values.items():
        if task in allocated:
            continue
        if task not in best:
            why = "no_offer"
        elif task in best_tasks:
            why = "misallocated"
        else:
            why = "capacity" if best[task] > 0 else "unprofitable"
        lost[why] += value
        count[why] += 1
    return {"value": lost, "tasks": count}
