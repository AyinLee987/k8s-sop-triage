from collections import Counter

import pytest

from scripts import cart_share as t


def test_branches():
    d = t.verified()
    assert len(d["front"]) == 8 and len(d["back"]) == 32
    items = d["tickets"]
    assert Counter(v["variants"]["first"]["expected"] for v in items.values()) == {
        "under": 4,
        "unknown": 4,
    }
    for v in items.values():
        arms = v["variants"]
        for error in (25, 100):
            raw = arms["r" + str(error)]
            b = arms["b" + str(error)]
            assert raw["expected"] == b["expected"]
            assert raw["card"] == {**b["card"], "重叠占比范围百分数": None}
            assert b["card"]["重叠占比范围百分数"]
        assert arms["first"]["card"]["完成日志写入时刻毫秒"] is None
    contrast = items["p049"]["variants"]
    assert contrast["b25"]["expected"] == "over"
    assert contrast["b100"]["expected"] == "unknown"


def test_initial_fields_are_per_ticket():
    d = t.verified()
    x = t.stage(
        d["tickets"], d["back"], {"p049": {"share": "unknown", "record": "xB340"}}
    )
    assert len(x.jobs) == 4 and all(k == "p049" for k, a in x.jobs.values())
    for text in x.prompts.values():
        assert (
            '"初报"' in text
            and "xB340" in text
            and "p049" not in text
            and "expected" not in text
        )
    with pytest.raises(ValueError):
        t.mark({"share": "over", "record": "xB340", "evidence": ""})


def test_raw_inputs_share_no_instruction_specific_to_a_branch():
    d = t.verified()
    cases = d["tickets"]
    first = t.stage(cases, d["front"])
    assert all("初报" not in text for text in first.prompts.values())
    assert len({x.splitlines()[-1] for x in first.prompts.values()}) == 8
    assert first.seal() == d["first"]
