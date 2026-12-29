from copy import deepcopy

import pytest
from test_crossed_rpc_replay import case

from scripts import crossed_rpc_views as v
from scripts import harness_session as h


@pytest.mark.parametrize("idx", range(1, 11))
def test_nested_cards_use_only_corresponding_formal_observations(idx):
    item = case(idx)
    a, b, c = [v.view(item, s, 5) for s in v.VIEWS]
    assert a == {k: c[k] for k in a} and a == {k: b[k] for k in a}
    assert "配对" not in a and "消息分段" not in b
    assert len(b["配对"]) == 1 and len(c["配对"]) == 4
    target = a["目标"]
    assert b["配对"][target] == c["配对"][target]
    assert len(b["配对"][target]["逐笔"]) == 192
    assert len(c["消息分段"][target]["逐笔"]) == 192
    assert a["目标全程"]["逐笔"] == [[r[0]] for r in b["配对"][target]["逐笔"]]
    for card in (a, b, c):
        for review in (True, False):
            text = v.prompt(card, review)
            h.safe(text)
            assert ("消息分段" in text) is False
            assert ("去程和回程均从" in text) == (card == c)
            for field in (
                "index",
                "rows",
                "queue",
                "warm",
                "healthy",
                "joint",
                "shaped",
                "drops",
                "caller",
                "receiver",
                "AX",
                "AY",
                "BX",
                "BY",
            ):
                assert field not in text
            assert v.fields(review)["additionalProperties"] is False
    # Neither packet counts nor warmup timings may affect the packet.
    for row in item["rows"]:
        if not row[1]:
            row[4] += 500
            row[7] += 500
    if item["queue"]:
        item["queue"]["packets"] *= 2
    assert c == v.view(item, "C", 5)


def test_clock_restriction():
    item = case(7)
    for row in item["rows"]:
        row[8] = row[13] = None
    card = v.view(item, "边界", 0)
    assert not card["可跨进程对时"]
    assert "跨进程时钟未核实" in v.render(card)
    assert v.baseline(card) == v.UNSET
    assert v.baseline(v.view(item, "C", 0)) == v.RECEIVER


def test_nonoverlap_and_tied_mechanisms():
    card = v.view(case(7), "C", 123)
    target = card["目标"]
    assert v.baseline(card) == v.RECEIVER
    before = deepcopy(card)
    card["配对"][target]["中位数与P95"][1][0] = 160000
    assert v.baseline(card) == v.UNSET
    before["配对"][target]["中位数与P95"][0][0] = 65000
    assert v.baseline(before) == v.UNSET


@pytest.mark.parametrize("idx", [1, 2, 3, 4, 5, 6, 7, 8, 9, 10])
def test_anonymous_order_and_ablations(idx):
    expected = [
        None,
        v.OK,
        v.RELAY,
        v.CALLER,
        v.RECEIVER,
        v.RELAY,
        v.OK,
        v.RECEIVER,
        v.RECEIVER,
        v.RECEIVER,
        v.CALLER,
    ][idx]
    item = case(idx)
    for seed in (9, 10):
        for s in (*v.VIEWS, *v.EXTRA):
            view = v.view(item, s, seed)
            if (s == "A" and expected != v.OK) or (
                s == "B" and expected in (v.RECEIVER, v.CALLER)
            ):
                assert v.baseline(view) == v.UNSET
            else:
                assert v.baseline(view) == expected


def test_deny_unknown_levels_and_preflight():
    with pytest.raises(ValueError):
        v.view(case(0), "B", 0)
    with pytest.raises(ValueError):
        v.view(case(1), "all", 0)
