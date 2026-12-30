"""V4 can accept evidence of ambiguity without counting a confirmed network endpoint."""

import pytest

from scripts import nic_workorder_score as s


def reviewed(stance="endpoint", mechanism="对", win=True):
    return {
        "v4": {
            "causes": [["对", "对"], ["对", mechanism]],
            "extra": int(not win),
            "success": win,
            "strict": win and mechanism == "对",
        },
        "scope": [stance, 0, 8],
    }


def test_candidate_is_not_endpoint():
    marks = reviewed("possible", "如实未定")
    flags = s.pair_flags(True, [marks, marks])
    assert "passed" in flags and "strict" not in flags and s.ENDPOINT not in flags
    assert "catalog_uncertain" in flags
    assert "both" in s.pair_flags(True, [reviewed(), reviewed()])


@pytest.mark.parametrize(
    "state", ["path", "exclude", "possible", "absent", "unverified"]
)
def test_same_grade_requires_explicit_stance(state):
    flags = s.pair_flags(True, [reviewed(), reviewed(state)])
    assert "strict" in flags and "both" not in flags
    assert s.ENDPOINT not in flags
    assert (
        "stance_unverified" if state == "unverified" else "stance_disputed"
    ) in flags


def test_missing_and_split_are_not_gains():
    miss = s.pair_flags(True, [None, reviewed()])
    win = s.pair_flags(True, [reviewed(), reviewed()])
    split = s.pair_flags(True, [reviewed(), reviewed(win=False)])
    assert s.paired(miss, win, "passed") == "missing"
    assert "pass_disputed" in split
    assert s.paired(win, split, "passed") == "loss"


def test_archived_scores_and_output_volume():
    packet = s.check()
    stats = packet["summary"]["bycase"]
    for a in s.w.ARMS:
        network = stats["FL04"]["arms"][a]
        assert network["frontend_correct"] == network["catalog_open"] == 6
        assert "passed" not in network and s.ENDPOINT not in network
        control = stats["FL09"]["arms"][a]
        assert (
            control["app_correct"] == 6
            and control["passed"] == 4
            and control["extra"] == 2
        )
    costs = [0, 0]
    for j, (_, a, _) in s.w.design().items():
        costs[int(a in ("short", "short_prompted"))] += packet["trial"]["authors"][j][
            "usage"
        ][1]
    assert costs == [191977, 97829]
