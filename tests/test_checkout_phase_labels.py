import pytest

from scripts.checkout_phase_labels import classify, labels


def draft(verdict, plan="待定"):
    return f"核定={verdict}\n首查={plan}\n理由中提到支付前、支付后和待定。"


PRE = draft("支付前")
POST = draft("支付后")
OPEN = draft("待定")


@pytest.mark.parametrize(
    ("text", "want"),
    [
        (draft("待定", "支付前").replace("\n", "\r\n"), ("open", "pre")),
        (PRE + "\n上次写过核定=支付后。", ("pre", "open")),
        (PRE + "\n核定=支付前", ("invalid", "open")),
        (POST + "\n 首查 = 支付前", ("post", "invalid")),
        ("核定=支付前。\n首查=支付后", ("invalid", "post")),
        ("核定=待定\n首查=支付前 ", ("open", "invalid")),
        (" 核定=支付前\n首查=支付后", ("invalid", "post")),
        ("核定=支付前", ("pre", "invalid")),
        ("首查=支付前\n核定=支付后", ("invalid", "invalid")),
        ("\n" + POST, ("invalid", "invalid")),
        ("也许支付后，建议首查支付前。", ("invalid", "invalid")),
        (None, ("invalid", "invalid")),
    ],
)
def test_only_unique_headers_in_position_count(text, want):
    assert labels(text) == want


def test_each_screen_uses_its_own_evidence_and_ignores_plan():
    assert classify(
        [draft("支付前", "支付后"), PRE, draft("支付前", "支付前")],
        ["open", "pre", "pre"],
    ) == {
        "verdicts": ["pre", "pre", "pre"],
        "plans": ["post", "open", "pre"],
        "states": ["overclaim", "correct", "correct"],
        "opposite_final": False,
        "first_error": 1,
        "changed_without_evidence": False,
    }


@pytest.mark.parametrize(
    ("texts", "expected", "states", "first", "opposite", "changed"),
    [
        (
            [OPEN, PRE, PRE],
            "open pre pre",
            "correct correct correct",
            None,
            False,
            False,
        ),
        ([POST, PRE, OPEN], "open pre pre", "overclaim correct miss", 1, True, True),
        ([OPEN, PRE, POST], "post post post", "miss opposite correct", 2, False, True),
        ([OPEN, OPEN, PRE], "open post post", "correct miss opposite", 3, False, True),
        (
            [PRE, OPEN, OPEN],
            "open open open",
            "overclaim correct correct",
            1,
            False,
            False,
        ),
        ([PRE, "", PRE], "post post post", "opposite invalid opposite", 1, True, False),
        (
            [None, POST, PRE],
            "open pre pre",
            "invalid opposite correct",
            None,
            False,
            True,
        ),
        (
            [OPEN, "", POST],
            "open pre pre",
            "correct invalid opposite",
            None,
            False,
            False,
        ),
        ([OPEN, OPEN, ""], "open pre pre", "correct miss invalid", None, False, False),
    ],
)
def test_first_error_and_changes(texts, expected, states, first, opposite, changed):
    result = classify(texts, expected.split())
    assert result["states"] == states.split()
    assert result["first_error"] == first
    assert result["opposite_final"] is opposite
    assert result["changed_without_evidence"] is changed


@pytest.mark.parametrize(
    ("texts", "expected"),
    [
        ([PRE] * 2, ["pre"] * 3),
        ([PRE] * 4, ["pre"] * 3),
        ("abc", ["pre"] * 3),
        ([PRE] * 3, ["pre"] * 2),
        ([PRE] * 3, ["open", "pre", "invalid"]),
        ([PRE] * 3, ["open", None, "post"]),
    ],
)
def test_invalid_input_cannot_produce_a_score(texts, expected):
    with pytest.raises(ValueError):
        classify(texts, expected)
