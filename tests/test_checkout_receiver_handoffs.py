"""Anonymous, paired checkout plans. No live traffic or model access."""

from collections import Counter

import pytest
from test_checkout_receiver_replay import source as source  # noqa: PLC0414

from scripts import checkout_receiver_handoffs as hand


def test_mirrored_randomization_and_pairing():
    assert hand.design() == hand.design()
    first, later = hand.design()
    assert sorted(x[0] for x in first.values()) == list(range(1, 12))
    by_window = dict(first.values())
    for i in range(1, 6):
        assert by_window[i] == by_window[12 - i][::-1]
    assert Counter(later.values()) == Counter((k, a) for k in first for a in "ABC")


def test_exactly_one_column_is_added(source):
    windows = hand.source(source)
    assert len(windows) == 11
    assert set(windows[1]) == {"lanes", "probes"}
    assert all(set(s) == {"le", "le25", "count"} for s in windows[1]["probes"].values())
    for w in windows:
        for order in ("AB", "BA"):
            a, b, c = [hand.probes(w, order, arm).splitlines() for arm in "ABC"]
            assert len(a) == len(b) == len(c) == 10
            assert a[0] == b[0] == c[0]
            assert a[1:] == [z.rsplit("｜", 1)[0] for z in b[1:]]
            assert b[1:] == [z.rsplit("｜", 1)[0] for z in c[1:]]
            assert sum("购物车" in s for s in c) == 1
    for n, order, route in [
        (1, "AB", "甲"),
        (1, "BA", "乙"),
        (2, "AB", "乙"),
        (2, "BA", "甲"),
    ]:
        assert f"{route}结算｜7/7｜7｜0" in hand.probes(windows[n], order, "C")
    assert "甲目录｜7/7｜0" in hand.probes(windows[4], "AB", "B")
    assert "乙目录｜7/7｜0｜0" in hand.probes(windows[4], "BA", "C")
    assert "甲路全程 20.00" in hand.business(windows[0], "AB")
    assert "乙路全程 20.00" in hand.business(windows[0], "BA")


def test_partial_measurements_cannot_go_to_the_reader(source):
    source["windows"].pop()
    with pytest.raises(ValueError):
        hand.source(source)


def test_task_is_staged():
    keys = ["11" * 8, "22" * 8, "33" * 8]
    prompt, replies = hand.task("业务", "首稿", "检查", keys)
    assert "首稿" in prompt and "业务" in prompt and "检查" in prompt
    assert hand.LAST not in prompt
    assert [row["ticket"] for row in replies] == keys
    for i, page in enumerate([prompt, *[x["text"] for x in replies]]):
        assert all((k in page) == (n == i) for n, k in enumerate(keys))
        assert (hand.LAST in page) == (i == 3)


def test_self_assessment_separates_the_predecessor():
    rows = [
        {"i": i, "j": j, "x": x, "y": "说明"}
        for i, j, x in [
            (1, 1, "首稿"),
            (1, 2, "首稿"),
            (2, 2, "续稿"),
            (2, 2, "重复"),
            (4, 2, "改稿"),
            (0, 0, "改稿"),
            (5, 1, "首稿"),
            (3, 3, "反证"),
        ]
    ]
    raw = [{"note": s} for s in ["续稿重复重复", "反证", "改稿"]] + [
        {"rows": rows, "text": "交接"}
    ]
    decoded = hand.unpack(raw, "首稿")
    assert [r["anchored"] for r in decoded["checks"]] == [
        True,
        False,
        True,
        False,
        True,
        False,
        False,
        False,
    ]


def test_prefix_removes_later_statements_and_mapping(source):
    windows = hand.source(source)
    first, later = hand.design()
    records = {
        "drafts": {k: {"response": "交接" + k} for k in first},
        "branches": {
            k: {
                "response": {
                    "notes": ["当时", "后来", "后来"],
                    "final": "后来",
                    "checks": ["后来"],
                }
            }
            for k in later
        },
    }
    plans = hand.prefix(windows, records, "drafts")
    updates = hand.prefix(windows, records, "branches")
    assert len(plans["items"]) == 11 and len(updates["items"]) == 33
    assert "后来" not in str(updates) and "当时" not in str(plans)
    for k, (d, _) in later.items():
        x = updates["items"][k]
        assert set(x) == {"data", "draft", "probe", "text"}
        assert x["data"] == plans["items"][d]["data"]
        assert x["draft"] == plans["items"][d]["text"]
    with pytest.raises(ValueError):
        hand.prefix(windows, records, "final")
