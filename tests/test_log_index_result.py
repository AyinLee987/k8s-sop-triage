from copy import deepcopy

import pytest

from scripts import log_index_result as res


def test_decisions_follow_only_the_runs_that_passed_first_stage():
    report = res.verified()
    first = report["scores"]["proceed"]
    assert list(report["blocks"]) == (["base", "index"] if first else ["base"])
    assert len(report["refs"]) == (32 if first else 16)
    assert all(block["calls"] == 16 for block in report["cost"].values())
    plan = res.s.verified()
    for slot, refs in report["refs"].items():
        if refs is not None:
            assert set(refs.values()) <= set(plan["usable"][slot[:-1]])


def test_cannot_trade_an_optional_reference_for_a_required_one():
    blocks = deepcopy(res.verified()["blocks"])
    part = blocks["base"]["part"]
    j = next(k for k, (_, code) in part["jobs"].items() if code.startswith("FR"))
    part["records"][j]["marks"] = {"refs": {"currencyservice": 0}, "sha": "0" * 64}
    with pytest.raises(ValueError):
        res.assemble(blocks)


def test_cannot_skip_the_gate():
    blocks = deepcopy(res.verified()["blocks"])
    if "index" in blocks:
        del blocks["index"]
    else:
        blocks["index"] = blocks["base"]
    with pytest.raises(ValueError):
        res.assemble(blocks)
