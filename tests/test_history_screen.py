from collections import Counter

import pytest

from scripts import history_screen as s
from scripts.holmes_pilot import FORMAT_V4


def report():
    return '上个时段有过短暂影响。\r\n```text\r\nreadout\r\n```\r\n\r\n```json\r\n{"root_causes":[]}\r\n```'


def test_blind_input_drops_only_final_block_and_empty_template():
    body = s.strip_decision(report())
    assert body == "上个时段有过短暂影响。\n```text\nreadout\n```"
    msg = s.prompt({"ticket": "工单" + FORMAT_V4 + "表格", "body": body})
    assert "root_causes" not in msg and "工单表格" in msg
    assert "readout" in msg


@pytest.mark.parametrize(
    "answer",
    [
        report() + "附言",
        report() + "\n" + report(),
        report().split("```json")[0],
        report().replace("readout", '"root_causes":[]'),
        report().split("\r\n\r\n")[-1],
    ],
)
def test_no_silent_fallback_to_original_list(answer):
    with pytest.raises(ValueError):
        s.strip_decision(answer)


def test_two_independent_permutations():
    papers = {(k, a): {} for k in s.CASES for a in ("sol", "astra")}
    plan = s.design(papers)
    assert len(plan) == 72 and plan == s.design(dict(reversed(papers.items())))
    assert Counter(v[:2] for v in plan.values()) == dict.fromkeys(papers, 2)
    assert set(plan.values()) == {(*k, rep) for k in papers for rep in (1, 2)}
    assert all(not k[0].startswith("FT") for k in plan.values())


def test_exact_positions_do_not_promote_missing_ambiguous_or_overlapping_quotes():
    assert s.locate("x" * 10, "x" * 9) is None
    body = "0123456789 abcdefghi 0123456789"
    marks = s.inspect(
        body,
        {
            "declared": "",
            "items": [
                {
                    "service": "cartservice",
                    "state": "unclear",
                    "phenomenon": "cart",
                    "reason": "context",
                    "early": "0123456789",
                    "current": "abcdefghi",
                }
            ],
        },
    )
    assert marks == {
        "items": [
            {
                "service": "cartservice",
                "state": "unclear",
                "early": None,
                "current": [11, 20],
            }
        ],
        "declared": [],
    }
    assert s.locate(body, "abcdefg") is None
    assert s.locate(body, "abcdefghI") is None
    with pytest.raises(ValueError):
        s.inspect(body, {"declared": "", "items": [{}]})
