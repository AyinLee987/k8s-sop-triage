"""Same visible rows, different array boundaries within one reply."""

import json
from copy import deepcopy
from itertools import chain

import pytest
from endpoint_page_replay import _facts, _input

from triage import endpoint_binding, endpoint_evidence


@pytest.mark.parametrize("layout", ["first", "last", "three"])
@pytest.mark.parametrize("reverse", [False, True])
@pytest.mark.parametrize("kind", ["direct", "member", "reuse"])
def test_partition_does_not_change_evidence_or_coordinates(kind, layout, reverse):
    control = _facts(_input(kind, "single", reverse))
    raw = _input(kind, layout, reverse)
    facts = _facts(raw)
    view, obs, audit, groups, proposals, aligned = facts
    assert view["slice_rows"] == obs["slices_with_ports"] == 3
    assert view["address_entries"] == obs["addresses"] == (6 if kind == "reuse" else 3)
    if kind != "reuse":
        assert facts == control
        assert groups["groups"][0]["first_full"] == [2] and audit["rows"][0]["followups"]
        if kind == "direct":
            assert aligned == {"call": 2, "visible_from": 3, "addresses": 3}
        else:
            assert [view["addresses_" + s] for s in ("ready", "not_ready", "unknown")] == [1, 1, 1]
        return
    assert facts[:4] == control[:4]
    (plan,) = proposals
    assert plan.summary == control[4][0].summary
    assert list(chain.from_iterable(plan.reconstructed)) == control[4][0].reconstructed[0]
    pages = json.loads(raw["tool_calls"][0]["result"]["data"])["results"]
    assert list(map(len, plan.reconstructed)) == list(map(len, pages))
    before = deepcopy(raw)
    for page in plan.reconstructed:
        for row in page:
            for m in row["e"]:
                assert m["p"] == [row["ports"][0]["port"]]
                m["p"].append(99)
    assert raw == before


def _alter(raw, change):
    call = raw["tool_calls"][-1]
    result = call["result"]
    old = result["data"]
    body = json.loads(old)
    change(body, body["results"])
    result["data"] = json.dumps(body)
    (msg,) = [m for m in raw["messages"] if m["role"] == "tool" and m["tool_call_id"] == call["tool_call_id"]]
    assert msg["content"].endswith(old)
    msg["content"] = msg["content"].removesuffix(old) + result["data"]
    return result


@pytest.mark.parametrize("kind", ["direct", "member", "reuse"])
@pytest.mark.parametrize(
    "change",
    [
        lambda b, p: p[1].clear(),
        lambda b, p: p[1][0].update(name=p[0][0]["name"]),
        lambda b, p: p[1][0].pop("ports"),
        lambda b, p: p.__setitem__(1, p[1][0]),
        lambda b, p: p.__setitem__(1, None),
        lambda b, p: b.update(total_items_processed=4),
        lambda b, p: b.update(total_items_processed=True),
        lambda b, p: b.update(matches_found=1),
        lambda b, p: b.update(stderr="partial"),
    ],
)
def test_cannot_cherry_pick_one_good_page(kind, change):
    raw = _input(kind, "first", False)
    _alter(raw, change)
    view, obs, audit, groups, plans, aligned = _facts(raw)
    assert view is aligned is None
    assert not obs.get("addresses")
    assert all(plan.summary["action"] != "reuse" for plan in plans)
    if kind != "reuse":
        assert not audit["rows"][0]["followups"]
        assert not groups["groups"][0]["first_full"]


@pytest.mark.parametrize("index", [0, 1, 2])
def test_ready_alias_conflict_in_any_page(index):
    call = _input("member", "three", False)["tool_calls"][-1]["result"]
    data = json.loads(call["data"])
    params = {
        **call["params"],
        "jq_expr": call["params"]["jq_expr"].replace("e:[", "flags:[.endpoints[]?.conditions.ready],e:["),
    }
    for page in data["results"]:
        page[0]["flags"] = [page[0]["e"][0]["r"]]
    assert endpoint_evidence.summarize(params, data, address_states=True)["addresses_ready"] == 1
    row = data["results"][index][0]
    row["flags"][0] = not row["flags"][0]
    with pytest.raises(ValueError):
        endpoint_binding.ready_check(params["jq_expr"], data)
    assert endpoint_evidence.summarize(params, data, address_states=True) is None
