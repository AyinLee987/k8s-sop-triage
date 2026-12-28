import json

import pytest

from scripts import pilot_qualifier_eval as ev
from scripts import pilot_qualifier_trial as t

TEXT = "窗口内的请求均成功，未观察到这一项对用户的影响"
FIRST = "第一项的判断与此无关"
ITEM = {"role": "secondary", "explains": TEXT}
PAPER = {
    "ticket": "工单中的时间窗口和主要症状",
    "report": json.dumps(
        {"root_causes": [{"explains": FIRST}, ITEM]}, ensure_ascii=False
    ),
    "secondary": {"2": ITEM},
}
FIND = {"item": 2, "quote": TEXT, "kind": "unseen", "reason": "缺少影响证据"}
NONE = {"item": 0, "quote": "", "kind": "none", "reason": "没有矛盾"}


@pytest.mark.parametrize(
    "override",
    [
        {"item": True},
        {"item": 3},
        {"quote": FIRST},
        {"quote": TEXT[:3]},
        {"kind": "none"},
    ],
)
def test_forged_citation(override):
    assert t.locate(PAPER, {**FIND, **override}) is None


def test_share_fallback_only():
    assert t.locate(PAPER, NONE) == 0
    assert t.locate(PAPER, FIND) == 2
    assert len({t.edit_packet(PAPER, arm, NONE)[0] for arm in t.ARMS}) == 1
    packets = [t.edit_packet(PAPER, arm, FIND)[0] for arm in t.ARMS]
    assert len(set(packets)) == 3
    q = [json.loads(p.splitlines()[-1]) for p in packets]
    assert q[2].pop("reread_original_words") == TEXT and q[2] == q[1]
    assert q[1].pop("reread_item") == 2 and q[1] == q[0]


def test_partial_quote_does_not_count_as_full():
    samples = {
        (c, w): {"secondary": {}}
        for c in ("FL01", "FL09", "FL04", "FL05")
        for w in ("sol", "astra")
    }
    for k in ev.PROTECT | set(ev.TARGETS):
        obj, mech, _, quote = ev.TARGETS.get(k, ("frontend", "cpu", "none", TEXT))
        samples[k]["secondary"]["2"] = {
            "object": obj,
            "mechanism": mech,
            "explains": quote,
        }
    records = []
    edits = []
    for (c, w), p in samples.items():
        target = ev.TARGETS.get((c, w))
        for rep in (1, 2):
            f = {
                "case": c,
                "author": w,
                "rep": rep,
                "tokens": 1,
                "cached": 0,
                "seconds": 1,
                "output": 1,
            }
            records.append(
                {
                    **f,
                    "found": 2 if target else 0,
                    "result": {"kind": target[2], "quote": target[3][2:]}
                    if target
                    else NONE,
                }
            )
            if p["secondary"]:
                edits.append({**f, "arms": list(t.ARMS), "move": False})
    r = ev.evaluate(samples, records, edits)
    assert sum(row["right_index"] for row in r["rows"]) == 16
    assert sum(row["full_qualifier"] for row in r["rows"]) == 12
    samples["FL09", "sol"]["secondary"]["2"]["mechanism"] = "config"
    with pytest.raises(ValueError):
        ev.targets(samples)
