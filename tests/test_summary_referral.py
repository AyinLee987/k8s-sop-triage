"""Visible service overlap can flag both refusal and confirmation."""

import pytest

from scripts import summary_referral as q


@pytest.mark.parametrize(
    "text,tag",
    [
        ("frontend 是次因", "literal"),
        ("未见 frontend 贡献", "literal"),
        ("只有前端待查", "alias"),
        ("日志正常", "none"),
        (None, "fallback"),
    ],
)
def test_clues_do_not_assume_truth(text, tag):
    assert q.clue("Deployment/frontend", text) == tag
    assert q.clue("frontend -> cartservice", text) == "fallback"


def test_no_coverage_for_unoffered_item():
    signals = {"2": "literal", "3": "none"}
    assert not q.select([3], signals, "literal")
    assert q.select([2, 3], signals, "literal")
    assert not q.select(None, signals, "guard")
    assert q.select([3], signals, "guard")


def test_no_read_of_downstream_action_if_not_selected():
    p = {"a": [2], "b": None}
    c = {"a": {"2": "none"}, "b": {"2": "literal"}}
    assert q.route("expanded", p, {}, c) == (set(), {"b"}, {"a": (2,), "b": ()})
    c["a"]["2"] = "alias"
    assert q.route("expanded_manual", p, {}, c) == (
        {"a"},
        {"a", "b"},
        {"a": (), "b": ()},
    )
    assert q.route("expanded", p, {"a": []}, c) == (
        {"a"},
        {"a", "b"},
        {"a": (), "b": ()},
    )


def test_uniform():
    assert q.chance(set(range(4)), {2, 3}, 1) == [0, 4]
    assert q.chance(set(range(4)), {2, 3}, 3) == [2, 4]


def test_known_control_risk_and_receipts():
    first, last = q.check()["score"]["trials"]
    assert first["literal"]["extra_unlabelled"] == [["H07", 2]]
    for data, baseline, calls in ((first, 19, 15), (last, 16, 13)):
        assert data["expanded"]["calls"] == calls < baseline == data["guard"]["calls"]
        assert data["expanded"]["passed"] == data["guard"]["passed"]
        assert data["expanded"]["extra_unlabelled"] == []
        assert data["expanded"]["items"][1:] == [0, 1]
        assert data["expanded"]["risks_hit"] == data["expanded"]["risks"] == 1
    assert [t["guard"][0] - t["expanded"][0] for t in q.historical_usage()] == [
        55640,
        41364,
    ]
