"""The counterfactual welfare on small hand-made result directories. Run with `make test`."""
import json
import random
import uuid
from datetime import datetime, timedelta, timezone

import pytest

import analyze
import counterfactual as cf

T0 = datetime(2026, 1, 1, tzinfo=timezone.utc)


def tid(i: int) -> str:
    return str(uuid.UUID(int=i + 1))


def aid(i: int) -> str:
    return str(uuid.UUID(int=1000 + i))


def write_run(directory, values: dict[str, int], auctions: list[dict], bids: dict[str, list[tuple]],
              extra_events: dict[str, list[dict]] | None = None, house: dict | None = None):
    """`auctions`: {"id", "tasks", "awards": [(bidder, [tasks], payment)] or None}, in closing order.
    `bids`: bidder -> [(auction id, [(tasks, ask, true_cost)])]."""
    directory.mkdir(parents=True, exist_ok=True)
    (directory / "bidders").mkdir(exist_ok=True)
    won = {}
    records = []
    for i, a in enumerate(auctions):
        outcome = None
        if a.get("awards") is not None:
            awards = [{"bidder_id": b, "task_ids": sorted(ts), "payment": p} for b, ts, p in a["awards"]]
            for b, ts, _ in a["awards"]:
                won.update({t: (b, a["id"]) for t in ts})
            allocated = {t for _, ts, _ in a["awards"] for t in ts}
            outcome = {"awards": awards, "unallocated": sorted(set(a["tasks"]) - allocated), "welfare": 0}
        records.append({"auction_id": a["id"], "task_ids": a["tasks"], "status": "cleared",
                        "closes_at": (T0 + timedelta(minutes=i)).isoformat(), "outcome": outcome})
    last = {t: a["id"] for a in auctions for t in a["tasks"]}
    tasks = [{"task_id": t, "spec": {"max_budget": v}, "submitted_at": T0.isoformat(),
              "status": "executing" if t in won else "unallocated", "bidder_id": won.get(t, (None,))[0],
              "auction_id": won.get(t, (None, last.get(t)))[1], "rounds": 1} for t, v in values.items()]
    (directory / "auctions.json").write_text(json.dumps(records))
    (directory / "tasks.json").write_text(json.dumps(tasks))
    for bidder, placed in bids.items():
        lines = [{"event": "bid", "auction_id": a, "sim_time": "2024-01-01 00:00:00+00:00",
                  "bundles": [{"tasks": list(ts), "ask": ask, "true_cost": true} for ts, ask, true in bundles]}
                 for a, bundles in placed]
        lines += (extra_events or {}).get(bidder, [])
        (directory / "bidders" / f"{bidder}.jsonl").write_text("".join(json.dumps(e) + "\n" for e in lines))
    if house is not None:
        (directory / "experiment.yaml").write_text(json.dumps({"house": house}))
    return directory


def test_optimum_takes_the_best_bundle_combination(tmp_path):
    t1, t2 = tid(1), tid(2)
    run = cf.load_run(write_run(tmp_path, {t1: 10, t2: 10}, [{"id": aid(1), "tasks": [t1, t2], "awards": []}], {
        "alice": [(aid(1), [([t1], 5, 5.0), ([t2], 5, 5.0), ([t1, t2], 6, 6.0)])],
        "bob": [(aid(1), [([t1], 3, 3.0)])],
    }))
    assert cf.optimum(run).welfare == pytest.approx(14)  # alice runs both (20 - 6) beats bob t1 + alice t2 (20 - 8)
    # Per task, each task goes to its cheapest single: bob t1 (10 - 3) and alice t2 (10 - 5)
    assert cf.replay(run, cf.PER_TASK, run.bidders).welfare == pytest.approx(12)


def test_per_task_cannot_use_the_bundle(tmp_path):
    t1, t2 = tid(1), tid(2)
    run = cf.load_run(write_run(tmp_path, {t1: 10, t2: 10}, [{"id": aid(1), "tasks": [t1, t2], "awards": []}], {
        "alice": [(aid(1), [([t1], 5, 5.0), ([t2], 5, 5.0), ([t1, t2], 6, 6.0)])],
    }))
    # Per task, alice wins both singles; her true cost for the pair is the bundle she offered (6), not 5 + 5
    per_task = cf.replay(run, cf.PER_TASK, run.bidders)
    assert per_task.welfare == pytest.approx(14) and per_task.count("bid") == 1


def test_a_reauctioned_task_counts_once(tmp_path):
    t1 = tid(1)
    # Round 1: alice marks up above the value, nobody wins. Round 2: she asks less and wins.
    run = cf.load_run(write_run(tmp_path, {t1: 10}, [
        {"id": aid(1), "tasks": [t1], "awards": []},
        {"id": aid(2), "tasks": [t1], "awards": [("alice", [t1], 9)]},
    ], {"alice": [(aid(1), [([t1], 12, 8.0)]), (aid(2), [([t1], 9, 8.0)])]}, house={"engine": "pay-as-bid"}))
    assert cf.optimum(run).welfare == pytest.approx(2)  # the old per-auction sum gave 4
    truthful = cf.replay(run, cf.COMBINATORIAL, run.bidders)
    assert truthful.welfare == pytest.approx(2) and [a.auction_id for a in truthful.awards] == [aid(1)]
    actual, unmatched = cf.achieved(run)
    assert actual.welfare == pytest.approx(2) and not unmatched


def test_replay_of_the_asks_reproduces_the_house(tmp_path):
    t1 = tid(1)
    auctions = [{"id": aid(1), "tasks": [t1], "awards": [("alice", [t1], 6)]}]  # VCG: alice paid bob's ask
    bids = {"alice": [(aid(1), [([t1], 4, 4.0)])], "bob": [(aid(1), [([t1], 6, 6.0)])]}
    run = cf.load_run(write_run(tmp_path / "ok", {t1: 10}, auctions, bids))
    assert cf.replay_mismatches(run, cf.house_mechanism(run.house)) == 0
    auctions[0]["awards"] = [("alice", [t1], 5)]
    run = cf.load_run(write_run(tmp_path / "bad", {t1: 10}, auctions, bids))
    assert cf.replay_mismatches(run, cf.house_mechanism(run.house)) == 1


def test_markup_shows_as_strategic_loss_and_does_not_pay(tmp_path):
    t1 = tid(1)
    # alice is cheaper (4) but asks 8, so bob (6) wins and is paid alice's ask
    directory = write_run(tmp_path, {t1: 10}, [{"id": aid(1), "tasks": [t1], "awards": [("bob", [t1], 8)]}], {
        "alice": [(aid(1), [([t1], 8, 4.0)])], "bob": [(aid(1), [([t1], 6, 6.0)])]})
    m = analyze.analyze(directory)
    w = m["welfare"]
    assert (w["optimum"], w["truthful"], w["achieved"]) == pytest.approx((6, 6, 4))
    assert w["losses"]["strategic"] == pytest.approx(2) and w["efficiency"] == pytest.approx(4 / 6)
    assert m["bidders"]["alice"]["misreport_gain"] == pytest.approx(-2)  # truthful, she would have won and made 2
    assert m["market"]["overpayment_ratio"] == pytest.approx(8 / 6)
    assert m["checks"]["replay_mismatches"] == 0


def test_an_award_without_a_known_cost_is_left_out_not_free(tmp_path):
    t1, t2 = tid(1), tid(2)
    directory = write_run(tmp_path, {t1: 10, t2: 10}, [
        {"id": aid(1), "tasks": [t1, t2], "awards": [("alice", [t1], 5), ("bob", [t2], 5)]}],
        {"alice": [(aid(1), [([t1], 5, 5.0)])]})  # bob's log is missing
    m = analyze.analyze(directory)
    assert m["checks"]["unmatched_awards"] == 1 and m["checks"]["unmatched_value"] == 10
    assert m["welfare"]["achieved"] == pytest.approx(5)


def test_per_task_award_uses_the_bidders_repriced_cost(tmp_path):
    t1, t2, t3, t4 = tid(1), tid(2), tid(3), tid(4)
    tasks = [t1, t2, t3, t4]  # four tasks: more than the bundles of up to three the bidder priced
    award = {"event": "award", "auction_id": aid(1), "tasks": tasks, "payment": 40, "ask": 8, "true_cost": 15.0,
             "combined": True, "deadline_miss": True, "sim_start": "2024-01-01 00:00:00+00:00",
             "sim_finish": "2024-01-01 00:10:00+00:00"}
    directory = write_run(tmp_path, dict.fromkeys(tasks, 10),
                          [{"id": aid(1), "tasks": tasks, "awards": [("alice", tasks, 40)]}],
                          {"alice": [(aid(1), [([t], 2, 2.0) for t in tasks])]}, {"alice": [award]},
                          house={"solver": "per-task"})
    m = analyze.analyze(directory)
    assert m["welfare"]["achieved"] == pytest.approx(40 - 15)
    assert m["checks"]["costs_from_award_event"] == 1
    assert m["welfare"]["late"] == {"awards": 1, "tasks": 4, "value": 40}


def test_losses_add_up_and_levels_are_ordered(tmp_path):
    """Random runs: several auctions, re-auctioned tasks, bundles, markups."""
    for seed in range(15):
        rng = random.Random(seed)
        tasks = [tid(i) for i in range(rng.randint(3, 8))]
        values = {t: rng.randint(5, 30) for t in tasks}
        auctions, pending, bids, i = [], list(tasks), {"alice": [], "bob": [], "carol": []}, 0
        while pending and i < 6:
            group = pending[:rng.randint(1, 4)]
            pending = pending[len(group):]
            a = aid(i := i + 1)
            for bidder, placed in bids.items():
                markup = rng.choice([0, 0, 0.5])
                offers = {}
                for _ in range(rng.randint(1, 5)):
                    ts = tuple(sorted(rng.sample(group, rng.randint(1, min(3, len(group))))))
                    true = rng.uniform(2, 12) * len(ts)
                    offers[ts] = (list(ts), int(true * (1 + markup)) + 1, true)
                for t in group:  # every task has a single offer, so per-task can always price what it awards
                    if (t,) not in offers:
                        true = rng.uniform(2, 12)
                        offers[(t,)] = ([t], int(true * (1 + markup)) + 1, true)
                placed.append((a, list(offers.values())))
            auctions.append({"id": a, "tasks": group, "awards": None})
            if rng.random() < 0.4 and pending:  # re-auction one of these tasks later
                pending.append(group[0])
        directory = write_run(tmp_path / str(seed), values, auctions, bids)
        # Let the house's mechanism make the awards, from the asks
        run = cf.load_run(directory)
        engine = cf.house_mechanism({}).build()
        allocated = set()
        for record, a in zip(run.auctions, auctions):
            won = cf.clear_auction(run, record, engine, [t for t in record.task_ids if t not in allocated], ())
            allocated |= {t for w in won for t in w.tasks}
            a["awards"] = [(w.bidder, sorted(w.tasks), round(w.payment)) for w in won]
        directory = write_run(tmp_path / str(seed), values, auctions, bids)

        w = analyze.analyze(directory, deviations=False)["welfare"]
        # Every allocation made of logged bundles is feasible for the optimum. Per-task replays are not ordered against
        # the combinatorial one: auctions clear one after another (greedy over time), and per-task can award sets
        # never offered as one bundle, so the mechanism loss can be negative.
        assert w["optimum"] >= w["truthful_comb"] - 1e-6
        assert w["optimum"] >= w["achieved"] - 1e-6
        assert sum(w["losses"].values()) == pytest.approx(w["optimum"] - w["realised"])


def test_lost_value_tells_capacity_from_misallocation(tmp_path):
    t1, t2, t3 = tid(1), tid(2), tid(3)
    # One bidder, one auction: it runs one bundle, so of three profitable singles only one can be run
    directory = write_run(tmp_path, {t1: 10, t2: 10, t3: 10}, [
        {"id": aid(1), "tasks": [t1, t2, t3], "awards": [("alice", [t1], 10)]}],
        {"alice": [(aid(1), [([t1], 2, 2.0), ([t2], 3, 3.0), ([t3], 12, 12.0)])]})
    lost = analyze.analyze(directory)["welfare"]["lost"]["tasks"]
    assert lost == {"no_offer": 0, "unprofitable": 1, "capacity": 1, "misallocated": 0}


def test_comparison_uses_the_best_optimum_on_the_same_trace(tmp_path):
    t1, t2 = tid(1), tid(2)
    # alice runs the pair as one job for 6; bob is cheaper per task (4 + 4) but has no synergy
    bundle = write_run(tmp_path / "comb", {t1: 10, t2: 10}, [{"id": aid(1), "tasks": [t1, t2], "awards": [("alice", [t1, t2], 8)]}],
                       {"alice": [(aid(1), [([t1], 5, 5.0), ([t2], 5, 5.0), ([t1, t2], 6, 6.0)])],
                        "bob": [(aid(1), [([t1], 4, 4.0), ([t2], 4, 4.0)])]})
    singles = write_run(tmp_path / "per", {t1: 10, t2: 10},  # per task: one auction each, so singles only
                        [{"id": aid(1), "tasks": [t1], "awards": [("bob", [t1], 5)]},
                         {"id": aid(2), "tasks": [t2], "awards": [("bob", [t2], 5)]}],
                        {"alice": [(aid(1), [([t1], 5, 5.0)]), (aid(2), [([t2], 5, 5.0)])],
                         "bob": [(aid(1), [([t1], 4, 4.0)]), (aid(2), [([t2], 4, 4.0)])]})
    rows = {"comb": analyze.analyze(bundle, False), "per": analyze.analyze(singles, False)}
    assert rows["per"]["welfare"]["efficiency"] == pytest.approx(1)  # against its own, lower, optimum
    assert rows["comb"]["welfare"]["bundling_gain"] == pytest.approx(2)
    analyze.compare(rows)
    assert rows["per"]["vs_best"]["gap"] == pytest.approx(2) and rows["per"]["vs_best"]["cost_ratio"] == pytest.approx(8 / 6)
    assert rows["comb"]["vs_best"]["gap"] == pytest.approx(0)


def test_flags_parse_both_forms_and_the_last_wins():
    assert analyze.flags(["run-data", "--config=a.yaml", "--compute-max-power", "12", "--config=b.yaml"]) == \
        {"config": "b.yaml", "compute_max_power": "12"}


def test_turnaround_splits_a_job_by_flops_and_uses_the_house_clock():
    sub = "2026-01-01T00:00:00+00:00"
    tasks = [{"task_id": "a", "submitted_at": sub, "status": "executing", "bidder_id": "x", "auction_id": "q", "rounds": 1,
              "spec": {"resources": {"flops": 1}}},
             {"task_id": "b", "submitted_at": sub, "status": "executing", "bidder_id": "x", "auction_id": "q", "rounds": 1,
              "spec": {"resources": {"flops": 3}}}]
    events = {"x": [{"event": "bid", "auction_id": "q", "sim_time": "2024-01-01 00:00:00+00:00"},
                    {"event": "finish", "tasks": ["a", "b"], "sim_start": "2024-01-01 00:01:00+00:00",
                     "sim_finish": "2024-01-01 00:01:40+00:00", "energy_kwh": 0.0, "grid_kwh": 0.0}]}
    house_bids = [{"auction_id": "q", "bidder_id": "x", "placed_at": "2026-01-01T00:00:05+00:00"}]  # house = sim + 2y + 5s
    q = analyze.qos(tasks, [{"auction_id": "q", "closes_at": sub}], events, house_bids, {"x": 0.036})
    # a: 60 s + 10 s (1/4 of 40 s) + 5 s; b: 60 + 40 + 5
    assert sorted([q["turnaround_s"]["p50"], q["turnaround_s"]["p99"]]) == [75.0, 105.0]
    assert q["energy_kwh_per_task"] == pytest.approx(0.036 * 40 / 3600 / 2)


def test_queueing_is_scheduling_loss_not_forecast(tmp_path):
    t1 = tid(1)
    done = {"event": "finish", "tasks": [t1], "sim_start": "2024-01-01 00:01:00+00:00",
            "sim_finish": "2024-01-01 00:02:00+00:00", "realised_cost": 7.5, "energy_kwh": 0.0, "grid_kwh": 0.0}
    queued = {"event": "award", "auction_id": aid(1), "tasks": [t1], "true_cost": 4.0, "scheduled_cost": 7.0,
              "delay_s": 60.0, "deadline_miss": False, "sim_start": "2024-01-01 00:01:00+00:00",
              "sim_finish": "2024-01-01 00:02:00+00:00"}
    directory = write_run(tmp_path, {t1: 10}, [{"id": aid(1), "tasks": [t1], "awards": [("alice", [t1], 4)]}],
                          {"alice": [(aid(1), [([t1], 4, 4.0)])]}, {"alice": [queued, done]})
    m = analyze.analyze(directory, False)
    w = m["welfare"]
    assert w["losses"]["scheduling"] == pytest.approx(3) and w["losses"]["forecast"] == pytest.approx(0.5)
    assert w["realised"] == pytest.approx(10 - 7.5)
    assert m["qos"]["queueing"]["awards"] == 1 and m["qos"]["queueing"]["delay_s"]["p50"] == 60


def test_ex_post_ir_catches_a_queued_job_paid_below_its_cost(tmp_path):
    t1, t2 = tid(1), tid(2)
    when = {"sim_start": "2024-01-01 00:01:00+00:00", "sim_finish": "2024-01-01 00:02:00+00:00"}
    # alice is paid her ask on both; t2 was queued behind t1 and now costs 7 against a payment of 5
    events = {"alice": [
        {"event": "award", "auction_id": aid(1), "tasks": [t1], "true_cost": 4.0, "scheduled_cost": 4.0, "delay_s": 0, **when},
        {"event": "award", "auction_id": aid(2), "tasks": [t2], "true_cost": 4.5, "scheduled_cost": 7.0, "delay_s": 60, **when},
        {"event": "finish", "tasks": [t1], "realised_cost": 4.0, "energy_kwh": 0.0, "grid_kwh": 0.0, **when}]}
    directory = write_run(tmp_path, {t1: 10, t2: 10},
                          [{"id": aid(1), "tasks": [t1], "awards": [("alice", [t1], 5)]},
                           {"id": aid(2), "tasks": [t2], "awards": [("alice", [t2], 5)]}],
                          {"alice": [(aid(1), [([t1], 5, 4.0)]), (aid(2), [([t2], 5, 4.5)])]}, events)
    market = analyze.analyze(directory, False)["market"]
    assert market["bidder_ir_violations"] == 0  # as bid, VCG's guarantee holds
    assert market["bidder_ir_violations_ex_post"] == 1 and market["bidder_ir_shortfall_ex_post"] == pytest.approx(2)
    assert market["ex_post_basis"] == {"realised": 1, "scheduled": 1, "bid": 0}
