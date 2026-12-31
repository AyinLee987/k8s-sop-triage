from copy import deepcopy

import pytest

from scripts import split_receipts_result as m


def test_only_the_new_batch_is_scored():
    r = m.verified()
    assert r["cost"]["calls"] == 32
    assert {k: x[0] for k, x in r["controls"].items()} == {"A": 7, "N": 2}
    assert {k: x[1] for k, x in r["controls"].items()} == {
        k: r["scores"]["arms"][k]["exact"] for k in "AN"
    }
    for k, a in r["scores"]["arms"].items():
        assert a["exact"] == sum(a["halves"])
        assert a["invalid"] + a["valid"] == 8
        assert set(map(int, a["all_refs"])).isdisjoint({14, *m.s.OMIT[k]})


@pytest.mark.parametrize(("arm", "removed"), [("A", 14), ("L", 3), ("E", 13)])
def test_cannot_use_other_read_for_evidence(arm, removed):
    b = deepcopy(m.verified()["block"])
    slot = next(j for j, (_, code) in b["part"]["jobs"].items() if arm == code[0])
    b["part"]["records"][slot].update(
        issue="", marks={"refs": {m.s.s.TARGET: removed}, "sha": "a" * 64}
    )
    with pytest.raises(ValueError):
        m.assemble(b)
