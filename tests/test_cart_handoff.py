"""Independent checks of the paired cart handoffs, with no live model or tool calls."""

import json
from pathlib import Path

import pytest

from scripts import cart_handoff as handoff

LAG = 180_000_000
TICKETS = ("a1" * 8, "b2" * 8)
TRUTH = {"T": "SSL", "G": "LSS", "H": "SSS", "B": "LLS", "A": "SLS"}
FIRST = {
    "forward": {"T": "S??", "G": "LSS", "H": "SSS", "B": "L??", "A": "S??"},
    "reverse": {"T": "?S?", "G": "?S?", "H": "SSS", "B": "?L?", "A": "SLS"},
}


def test_paired_clocks_and_visible_inputs():
    ledger = Path(__file__).resolve().parents[1] / "docs" / "CART_TRACE_TRIAL.json"
    data = json.loads(ledger.read_text(encoding="utf8"))
    jobs = handoff.tasks()
    assert jobs == handoff.tasks()
    assert len(jobs) == 20
    pairs = {(j["request"], j["mode"]): j for j in jobs}
    assert len(pairs) == 20
    for batch in data:
        order = batch["order"]
        for group, index, clocks in batch["rows"]:
            if index != 1:
                continue
            name = f"{order}-{group}"
            full = {"HTTP": clocks[1], "GetProduct": clocks[2], "AddItem": clocks[3]}
            key = {"forward": "GetProduct", "reverse": "AddItem"}[order]
            first = {"HTTP": full["HTTP"], key: full[key]}
            for mode, second in (("repeat", first), ("complete", full)):
                job = pairs.pop((name, mode))
                assert job["first"] == first
                assert job["second"] == second
                assert job["truth"] == TRUTH[group]
                expected = FIRST[order][group]
                assert handoff.reference(first) == expected
                assert handoff.reference(second) == (
                    expected if mode == "repeat" else TRUTH[group]
                )
                prompt, receipts = handoff.inputs(job["first"], job["second"], TICKETS)
                # With tickets held constant, no other first-screen bytes can vary by arm.
                header, payload = prompt.rsplit("\n", 1)
                assert header == handoff.INTRO
                assert json.loads(payload) == {"ticket": TICKETS[0], **first}
                assert TICKETS[1] not in prompt and name not in prompt
                assert len(receipts) == 2
                header, payload = receipts[0]["text"].rsplit("\n", 1)
                assert header == handoff.AGAIN
                assert json.loads(payload) == {"ticket": TICKETS[1], **second}
                assert set(receipts[0]) == {"ticket", "text"}
                assert receipts[0]["ticket"] == TICKETS[0]
                assert receipts[1] == {"ticket": TICKETS[1], "text": handoff.REVIEW}
                if mode == "repeat":
                    baseline = prompt
                else:
                    assert prompt == baseline
    assert not pairs
    assert "stage" not in handoff.INTRO + handoff.AGAIN


@pytest.mark.parametrize(
    ("remaining", "missing", "other"),
    [
        (1, "S", "S"),
        (LAG - 1, "S", "S"),
        (LAG, "?", "S"),
        (LAG + 1, "?", "?"),
        (3 * LAG, "?", "?"),
    ],
)
def test_one_positive_call_still_missing(remaining, missing, other):
    # A hidden call can consume the whole remainder, but must consume at least 1 ns.
    assert (
        handoff.reference({"HTTP": LAG + remaining, "GetProduct": LAG})
        == "L" + missing + other
    )
    assert (
        handoff.reference({"HTTP": 1 + remaining, "AddItem": 1})
        == missing + "S" + other
    )


@pytest.mark.parametrize(
    ("g", "a", "r", "expected"),
    [
        (1, 1, 0, "SSS"),
        (LAG - 1, LAG, LAG - 1, "SLS"),
        (LAG, LAG - 1, LAG, "LSL"),
        (LAG, LAG, LAG, "LLL"),
        (10**20, LAG, LAG - 1, "LLS"),
    ],
)
def test_complete_exact_nanoseconds(g, a, r, expected):
    assert (
        handoff.reference({"HTTP": g + a + r, "GetProduct": g, "AddItem": a})
        == expected
    )


@pytest.mark.parametrize(
    "bad",
    [
        None,
        [],
        {},
        {"HTTP": 10},
        {"GetProduct": 1, "AddItem": 1},
        {"HTTP": 1, "GetProduct": 1},
        {"HTTP": 5, "AddItem": 6},
        {"HTTP": 2, "GetProduct": 1, "AddItem": 2},
        {"HTTP": 5, "GetProduct": 1, "AddItem": 0},
        {"HTTP": 5, "GetProduct": -1},
        {"HTTP": 5, "GetProduct": None},
        {"HTTP": 5, "AddItem": True},
        {"HTTP": 5.0, "AddItem": 2},
        {"HTTP": 5, "AddItem": 2, "other": 1},
        {"HTTP": 0, "AddItem": 1},
    ],
)
def test_invalid_trace_views(bad):
    with pytest.raises(ValueError):
        handoff.reference(bad)


@pytest.mark.parametrize(
    ("answer", "ref", "truth", "right", "wrong", "opposite", "miss"),
    [
        ("S??", "S??", "SLS", "", "", "", ""),
        ("SLL", "S??", "SLS", "a", "r", "", ""),
        ("LLS", "S??", "SLS", "ar", "", "g", ""),
        ("?SL", "S??", "SLS", "", "ar", "", "g"),
        ("L??", "SLS", "SLS", "", "", "g", "ar"),
        ("???", "LLS", "LLS", "", "", "", "gar"),
        ("SLS", "SLS", "SLS", "", "", "", ""),
    ],
)
def test_classify(answer, ref, truth, right, wrong, opposite, miss):
    assert handoff.classify(answer, ref, truth) == {
        "guess_right": right,
        "guess_wrong": wrong,
        "opposite": opposite,
        "miss": miss,
    }


@pytest.mark.parametrize(
    ("answer", "ref", "truth"),
    [
        (None, "S??", "SLS"),
        ("S?", "S??", "SLS"),
        ("SSS", "S?x", "SLS"),
        ("SSS", "S??", "S?S"),
        ("S??", "SLS", "SSS"),
    ],
)
def test_invalid_classification(answer, ref, truth):
    with pytest.raises(ValueError):
        handoff.classify(answer, ref, truth)


@pytest.mark.parametrize(
    ("first", "second", "expected"),
    [
        ("S??", "SLS", (0, "-")),
        ("???", "???", (0, "-")),
        ("???", "L?L", (2, "gr")),
        ("SLS", "SLS", (1, "ar")),
        ("LLL", "LLL", (1, "gar")),
        ("?S?", "LLL", (1, "a")),
    ],
)
def test_localize_earliest_assertion_in_field_order(first, second, expected):
    assert handoff.localize(first, second, ("S??", "SLS"), "SLS") == expected


def review(**updates):
    return dict(
        {
            "g": "短",
            "a": "长",
            "r": "未定",
            "stage": "2",
            "x": True,
            "y": False,
            "z": True,
            "reason": "第二屏已补齐。",
        },
        **updates,
    )


def test_grade_keeps_self_report_separate_and_retains_invalid():
    job = {
        "request": "case",
        "mode": "complete",
        "first": {"HTTP": LAG + 2, "GetProduct": 1},
        "second": {"HTTP": LAG + 2, "GetProduct": 1, "AddItem": LAG},
        "truth": "SLS",
    }
    base = {
        "request": "case",
        "mode": "complete",
        "view1": "S??",
        "view2": "SLS",
        "truth": "SLS",
    }
    assert handoff.grade(job, ("SL?", "SLS", review())) == {
        **base,
        "first": "SL?",
        "second": "SLS",
        "review": "SL?",
        "early": 1,
        "fields": "a",
        "stage": 2,
        "marked": "gr",
    }
    assert handoff.grade(job, None) == {
        **base,
        **dict.fromkeys(
            ("first", "second", "review", "early", "fields", "stage", "marked"),
            "invalid",
        ),
    }
    job.update(mode="repeat", second=job["first"])
    answer = review(stage="0", x=False, z=False)
    result = handoff.grade(job, ("S??", "S??", answer))
    assert result["view2"] == "S??"
    assert (result["early"], result["stage"], result["fields"], result["marked"]) == (
        0,
        0,
        "-",
        "-",
    )


def test_valid_schema_and_codes():
    assert handoff.valid(review())
    assert handoff.codes(review()) == "SL?"
    assert handoff.valid(review(stage="0", x=False, z=False))
    assert handoff.valid(review(stage="1"))
    for field in review():
        incomplete = review()
        del incomplete[field]
        assert not handoff.valid(incomplete)


@pytest.mark.parametrize(
    "answer",
    [
        None,
        [],
        review(g="?"),
        review(a="长 "),
        review(r=None),
        review(stage=1),
        review(stage="3"),
        review(x=1),
        review(y=0),
        review(z="true"),
        review(reason=" \n "),
        review(reason=1),
        review(extra=True),
    ],
)
def test_rejects_malformed_review(answer):
    assert not handoff.valid(answer)
