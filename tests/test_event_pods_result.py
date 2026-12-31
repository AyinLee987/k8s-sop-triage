import pytest

from scripts import event_pods_result as r
from triage.event_pods import Join


def item(i, listed=False, killed=True):
    return {
        "id": "E" + str(i),
        "listed": listed,
        "killing": killed,
        "identities": 1,
        "success_after_table": None,
    }


def trial(gaps, names, labels, page, links):
    calls = len(gaps)
    logs = []
    for n, name in enumerate(names, 1):
        if name:
            cut = max((i for i, g in enumerate(gaps[:n]) if g >= 2), default=0)
            logs.append({"n": n, "pod": name, "cut": {"2": cut}, "alerts": {"2": []}})
    case = {"logs": logs, "calls": calls, "gaps_ns": [g * 10**9 for g in gaps]}
    return r.scene(page, case, links, labels, "2")


@pytest.mark.parametrize("command", ["pods", "events"])
def test_fresh_empty_invalidates_previous_page(command):
    def data(verb):
        return [
            {
                "kind": "Event" if verb == "events" else "Pod",
                "metadata": {"name": "x", "namespace": "ns"},
            }
        ]

    j = Join("ns")
    j.feed(1, [command], data(command))
    j.feed(2, [command], [])
    other = "pods" if command == "events" else "events"
    assert j.feed(3, [other], data(other)) is None
    assert j.feed(4, [command], data(command)).issued == 4


def test_no_first_name_credit_for_repeated_requests_in_a_later_batch():
    page = {
        "items": [item(1), item(2), item(3), item(4), item(5, True)],
        "pods": 1,
        "events": 2,
    }
    row = trial(
        [0, 0, 0, 2, 0, 3, 0, 0],
        [None, None, "a", "a", "b", "c", "d", "a"],
        ["missing", "missing", "missing", "missing", "ok", "missing"],
        page,
        {"E1": "a", "E2": "b", "E3": "c", "E5": "d"},
    )
    e = row["rules"]["E"]
    assert e["hits"] == [5, 6] and e["counts"]["scene_first"] == 0
    assert e["counts"]["repeat"] == 2 and e["counts"]["late_first"] == 2
    assert e["counts"]["never"] == 1 and e["counts"]["ok"] == 0
    assert row["rules"]["K"]["counts"]["ok"] == 1
    assert row["counts"]["later_new"] == 2 and row["counts"]["later_ok"] == 1
    assert not r.summarize({"01-A": row})["keep"]


def test_missing_pair_kept_and_bursts_counted_once():
    row = trial(
        [0, 0, 1, 2],
        ["a", "b", "b", "c"],
        ["missing", "missing", "missing", "ok"],
        None,
        {},
    )
    totals = r.summarize({"01-A": row})["totals"]
    assert totals["sites"] == 1 and totals["joined"] == 0
    assert totals["first"] == 2 and totals["same_new"] == 1
    assert totals["same_repeat"] == 1 and totals["later_ok"] == 1
    assert row["rules"]["E"]["counts"]["offered"] == 0


def test_no_future_read_backfills_and_no_join_collisions():
    page = {"items": [item(1), item(2)], "pods": 2, "events": 3}
    row = trial(
        [0, 1, 1, 1],
        ["a", None, None, "b"],
        ["ok", "missing"],
        page,
        {"E1": "a", "E2": "b"},
    )
    metrics = row["rules"]["E"]["counts"]
    assert (
        metrics["past_only"]
        == metrics["same_batch_only"]
        == metrics["prior_success"]
        == 1
    )
    assert metrics["first"] == 0
    with pytest.raises((ValueError, AssertionError)):
        trial(
            [0, 1, 1, 1],
            ["a", None, None, "b"],
            ["ok", "missing"],
            page,
            {"E1": "a", "E2": "a"},
        )


def test_actual_site_counts_and_name_load():
    reports = r.verified()
    assert reports["1"] == reports["2"] == reports["5"]
    s = reports["2"]["report"]
    t = s["totals"]
    assert (t["first"], t["repeat"], t["ok"], t["other"]) == (30, 4, 317, 0)
    assert t["same_new"] == 20 and t["later_new"] == 0
    assert t["R_repeat"] == 4 and not t["R_first"]
    e = s["rules"]["E"]
    assert e == s["rules"]["EK"] and e["offered"] == 56 and e["never"] == 26
    assert s["rules"]["K"]["ok"] == 2 and e["ok"] == 0
    assert e["first"] == 30 and e["late_first"] == 0 and e["late_repeat"] == 4
    assert s["keep"] == "E"
