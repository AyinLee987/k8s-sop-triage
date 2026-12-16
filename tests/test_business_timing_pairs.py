"""Keep what the investigator sees independent of the number and location of delay controls."""

import pytest

from experiments.business import timing_pairs as pairs


def server_delay(inside, residual):
    return {
        "initial": {"client_total": "long", "handler": "long" if inside == "handler" else "short"},
        "client": {"before_rpc": "short", "rpc": "long", "after_rpc": "short"},
        "server": {
            "service_total": "long",
            "before_handler": "long" if inside == "server_before" else "short",
            "after_handler": "long" if inside == "server_after" else "short",
        },
        "residual": {"rpc_uncovered": residual},
    }


@pytest.mark.parametrize("inside", ["handler", "server_after", "server_before"])
@pytest.mark.parametrize("order", ["client", "server"])
@pytest.mark.parametrize("extra", ["short", "long", "uncertain"])
def test_only_revealed_pages_change_the_decision(inside, order, extra):
    data = server_delay(inside, extra)
    calls = []

    def query(name):
        calls.append(name)
        return data[name]

    first = pairs.investigate(data["initial"], query, order + "_first")
    assert calls == [order, "server" if order == "client" else "client"]
    assert first["decision"] is None and first["stop"] == "budget"
    assert first["steps"][-1]["remaining"] == [inside, inside + "+rpc_residual"]
    calls.clear()
    more = pairs.investigate(data["initial"], query, order + "_plus")
    assert more["steps"][:-1] == first["steps"]
    assert calls[-1] == "residual" and len(calls) == 3
    if extra == "uncertain":
        assert more["decision"] is None and more["stop"] == "incomplete"
    else:
        assert more["decision"] == inside + ("+rpc_residual" if extra == "long" else "")


def test_confident_stops_and_inconsistent_prefixes_do_not_peek():
    def never(page):
        pytest.fail(f"unexpected extra page {page}")

    def client_only(page):
        assert page == "client"
        return {"before_rpc": "long", "rpc": "short", "after_rpc": "long"}

    for plan in ("client_plus", "server_plus"):
        initial = {"client_total": "short", "handler": "short"}
        assert pairs.investigate(initial, never, plan)["decision"] == "normal"
        assert pairs.investigate({**initial, "handler": "long"}, never, plan)["stop"] == "inconsistent"
        assert pairs.investigate({**initial, "target": "T00"}, never, plan)["stop"] == "incomplete"
    r = pairs.investigate({"client_total": "long", "handler": "short"}, client_only, "client_plus")
    assert r["decision"] == "client_before+client_after"
    assert len(r["steps"]) == 2


def test_three_distinct_delays_are_outside_protocol():
    data = server_delay("handler", "short")
    data["client"].update(before_rpc="long", after_rpc="long")
    run = pairs.investigate(data["initial"], data.get, "client_plus")
    assert run["stop"] == "inconsistent" and len(run["steps"]) == 2


def test_balanced_design_includes_normal_and_all_single_controls():
    r = pairs.design()
    assert r["source"] == "ideal_bands" and r["conditions"] == 22
    assert len(r["indistinguishable_without_residual"]) == 3
    all_plans = r["groups"]["all"]
    assert [all_plans[k]["exact"] for k in pairs.PLANS] == [1, 6, 4, 16, 16, 22, 22]
    assert [all_plans[k]["queries"] for k in pairs.PLANS] == [0, 21, 21, 37, 39, 43, 45]
    for plan, n in (("client", 7), ("server", 11)):
        assert all_plans[plan + "_plus"]["residual"] == 6
        assert r["groups"]["single"][plan + "_first"]["abstained"] == 3
        legacy = r["groups"]["pair"]["single_" + plan + "_first"]
        assert (legacy["partial"], legacy["abstained"], legacy["exact"]) == (n, 15 - n, 0)
        assert r["groups"]["pair"][plan + "_first"]["exact"] == 12
        assert r["groups"]["pair"][plan + "_plus"]["exact"] == 15


def test_abstention_and_false_negative_are_distinct():
    assert pairs.outcome(None, "normal") == "abstained"
    assert pairs.outcome("normal", "normal") == "exact"
    assert pairs.outcome("normal", "handler+rpc_residual") == "wrong"
    assert pairs.outcome("handler", "handler+rpc_residual") == "partial"
    assert pairs.outcome("handler+server_after", "handler+rpc_residual") == "wrong"
    with pytest.raises(ValueError):
        pairs.score({"a": {}}, {"b": "normal"})
    with pytest.raises(ValueError):
        pairs.score({"a": {}}, {"a": "normal+handler"})
