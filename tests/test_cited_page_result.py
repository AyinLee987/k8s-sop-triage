from copy import deepcopy

import pytest

from scripts import cited_page_result as log


def test_results_include_exactly_the_allowed_stages_and_all_references():
    data = log.verified()
    plan = log.c.verified()
    stages = ["base"] + (["test"] if data["scores"]["proceed"] else [])
    assert list(data["blocks"]) == stages
    for stage in stages:
        assert data["costs"][stage]["calls"] == len(plan["jobs"][stage])
    for k, votes in data["refs"].items():
        assert len(votes) == (24 if len(stages) == 2 else 8)
        for code, items in votes.items():
            if items is not None:
                assert set(items.values()) <= set(plan["cases"][k]["usable"][code[0]])


def test_cannot_bypass_the_repeatability_check():
    blocks = deepcopy(log.verified()["blocks"])
    if "test" in blocks:
        del blocks["test"]
    else:
        blocks["test"] = blocks["base"]
    with pytest.raises(ValueError):
        log.assemble(blocks)


def test_cannot_silently_switch_arm_order():
    blocks = deepcopy(log.verified()["blocks"])
    jobs = blocks["base"]["part"]["jobs"]
    jobs["001"], jobs["002"] = jobs["002"], jobs["001"]
    with pytest.raises(ValueError):
        log.assemble(blocks)
