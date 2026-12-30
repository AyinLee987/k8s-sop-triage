"""R277. Abstaining, missing and opposing an edit are different outcomes."""

import pytest

from scripts import impact_period_score as s

Q = ["explains", 2, 5]


def test_veto_only_checks_proposals():
    direct = {"first": 2, "quotes": [[2, *Q]]}
    assert s.actions([2, 3], direct, None)["guard"] == {2: "missing", 3: "keep"}
    missing = s.actions([2, 3], None, {"evidence": [[2, Q, []], [3, [], Q]]})
    assert missing["guard"] == {2: "missing", 3: "missing"}
    assert missing["extract"] == {2: "keep", 3: "move"}
    for a, b, expected in (
        (Q, Q, "review"),
        (Q, [], "keep"),
        ([], Q, "move"),
        ([], [], "move"),
    ):
        res = s.actions([2, 3], direct, {"evidence": [[2, a, b], [3, [], Q]]})
        assert res["guard"] == {2: expected, 3: "keep"}
    with pytest.raises(ValueError):
        s.actions([2, 3], direct, {"evidence": [[3, Q, Q], [2, Q, Q]]})


def test_unknown_does_not_identify_the_first_error():
    truth = {"a": {2: False, 3: True}, "b": {2: None, 3: True}, "c": {2: None}}
    a = {"a": {2: "review", 3: "move"}, "b": {2: "keep", 3: "move"}, "c": {2: "keep"}}
    result = s.summary(truth, a)
    assert result["exact"] == ["b"]
    assert result["first"] == []
    assert result["counts"]["unknown"] == {"keep": 2}
    b = {**a, "a": {2: "keep", 3: "move"}, "c": {2: "missing"}}
    result = s.summary(truth, b)
    assert result["first"] == ["a"]
    assert s.both(truth, [a, b]) == {
        "keep": {"disagree": 1},
        "move": {"move": 2},
        "unknown": {"keep": 1, "missing_either": 1},
    }


def test_missing_traces_never_win():
    rows = {j: {"marks": None, "issue": "events"} for j in s.q.design()}
    data = s.score(rows)
    assert data["eligible"]["known"] == 24
    for arm in ("S", "extract", "guard"):
        assert not data["stable"][arm]["exact"]
        assert data["stable"][arm]["counts"]["move"] == {"missing": 16}
    for trial in data["trials"]:
        assert not trial["additional"]
        assert trial["paired"]["complete_known"] == 0


def test_signed_transfer_covers_exactly_the_other_nine_cases():
    d = s.check()
    score = d["score"]
    assert score["eligible"] == {"first": 10, "known": 24}
    assert score["issues"] == {"S": {"": 58}, "extract": {"": 58}}
    assert [len(t["additional"]) for t in score["trials"]] == [16, 17]
    stable = score["stable"]
    assert [len(stable[a]["exact"]) for a in s.STRATEGIES] == [11, 13, 19, 20, 21]
    assert set(stable["guard"]["exact"]) - set(stable["S"]["exact"]) == {
        "FL08-r3",
        "FV02-r1",
    }
    assert stable["guard"]["counts"]["keep"] == {"keep": 11}
    assert stable["guard"]["counts"]["move"] == {"move": 13, "keep": 3}
    assert stable["extract"]["counts"]["move"]["review"] == 3
    assert d["usage"]["extra"]["total"] == [448074, 3368, 226304]
