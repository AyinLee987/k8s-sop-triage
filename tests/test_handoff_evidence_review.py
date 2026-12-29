"""Verify all four recitations hold the source and output protocol fixed."""

from collections import Counter

import pytest

from scripts import handoff_evidence_review as r


def sample():
    items = [
        {
            "role": role,
            "object": "component",
            "cause": "调用拥塞",
            "explains": "用户等待",
            "evidence": ["原始记录", "同一时段"],
        }
        for role in ("primary", "secondary")
    ]
    return r.prior.project(r.prior.FORMAT_V4, items), items


def test_only_selected_factors_change():
    base, items = sample()
    p = r.include(base, items)
    F, E, G, EG = (r.prompt(p, a) for a in r.ARMS)
    assert F == r.prior.prompt(base, "F")
    assert E == r.prior.prompt(p, "F")
    assert E.count("原始记录") == 2 and "原始记录" not in F
    assert G.replace(r.GUARD + "\n", "") == F
    assert EG.replace(r.GUARD + "\n", "") == E
    assert r.prior.project(p["工单"], p["初稿"]) == base
    assert "evidence" not in base["初稿"][0]


def test_balanced_archives_no_new_draft_leak():
    actual = Counter(map(tuple, r.design().values()))
    assert actual == {(s, a, n): 1 for s in r.slots() for a in r.ARMS for n in (1, 2)}
    assert len(actual) == 264 and all(not k.startswith("D") for k in r.slots())


@pytest.mark.parametrize(
    "evidence", [None, 12, [], [""], [["嵌套"]], ["FV08"], ["来自 HolmesGPT"]]
)
def test_bad_evidence(evidence):
    base, items = sample()
    items[1]["evidence"] = evidence
    with pytest.raises(ValueError):
        r.include(base, items)


def test_misaligned():
    base, items = sample()
    with pytest.raises(ValueError):
        r.include(base, items[::-1])
