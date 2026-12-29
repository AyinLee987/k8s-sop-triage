"""Only synthetic reports are sent to the parser. No CLI or private files."""

from collections import Counter

import pytest

from scripts import symptom_holmes as hm


def test_fixed_case_mix():
    slots = hm.eligible()
    assert len(slots) == 42 and sum(len(ix) for ix in slots.values()) == 18
    assert not any(slots[s] for s in hm.old.EXCLUDED)
    groups = Counter(s.startswith(hm.cross.FORMAL) for s, ix in slots.items() if ix)
    assert groups == {True: 3, False: 12}
    assert Counter(tuple(v) for v in hm.design().values()) == {
        (s, a, rep): 1 for s, ix in slots.items() if ix for a in "ABC" for rep in (1, 2)
    }


def test_only_recover_ordinals_from_c_and_still_check_draft(monkeypatch):
    seen = []
    monkeypatch.setattr(hm.number.review, "revised", lambda p, m: seen.append(m))
    report = {
        "ticket": "用户反馈：页面打开太慢。",
        "list": [
            {"role": "primary", "explains": "访问延迟。"},
            {"role": "secondary", "explains": "仅有一次拒卡。"},
        ],
    }
    item = {
        "index": 2,
        "target_quote": "页面打开太慢",
        "impact_quote": "仅有一次拒卡",
        "move": True,
        "period": "current",
        "link": "different",
    }
    assert not hm.evaluate(report, "C", {"items": [item]})["shifted"]
    item["index"] = 1
    assert hm.evaluate(report, "C", {"items": [item]})["shifted"]
    assert not hm.evaluate(report, "B", {"move": [2]})["shifted"]
    for a in "AB":
        with pytest.raises(ValueError):
            hm.evaluate(report, a, {"move": [1]})
    report["list"][0]["explains"] += item["impact_quote"]
    with pytest.raises(ValueError):
        hm.evaluate(report, "C", {"items": [item]})
    assert seen == [[2], [2], [2]]
