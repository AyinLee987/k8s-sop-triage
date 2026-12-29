from itertools import product

import pytest

from scripts.checkout_scope_loss import evaluate

GOLD = ["yes", "no", "none"]
ORDERS = ["orders", True, 1]
PROBES = ["probes", True, 1]


def test_probe_receipt_is_required_even_for_none():
    assert evaluate("base", [ORDERS], GOLD, GOLD) == {
        "ok": False,
        "enough": False,
        "loss": "submit",
        "grades": ["correct", "correct", "unsupported"],
    }
    assert evaluate("median", [PROBES], GOLD, GOLD) == {
        "ok": True,
        "enough": True,
        "loss": "none",
        "grades": ["correct"] * 3,
    }


def test_unsupported_guess_is_separate_from_wrong_and_from_abstention():
    result = evaluate("base", [PROBES], ["no", "unknown", "A"], GOLD)
    assert result == {
        "ok": False,
        "enough": False,
        "loss": "submit",
        "grades": ["unsupported", "unknown", "wrong"],
    }
    assert evaluate("base", [PROBES], GOLD, GOLD)["grades"] == [
        "unsupported",
        "unsupported",
        "correct",
    ]


def test_full_evidence_can_only_locate_error_at_submission():
    result = evaluate("base", [ORDERS, PROBES], ["unknown", "yes", "none"], GOLD)
    assert result == {
        "ok": False,
        "enough": True,
        "loss": "submit",
        "grades": ["unknown", "wrong", "correct"],
    }


@pytest.mark.parametrize(
    "calls,enough",
    [
        ([], False),
        ([["cpu", True, 1]], False),
        ([ORDERS, PROBES], True),
    ],
)
def test_missing_does_not_attribute(calls, enough):
    assert evaluate("base", calls, None, GOLD) == {
        "ok": False,
        "enough": enough,
        "loss": "missing",
        "grades": ["missing"] * 3,
    }


@pytest.mark.parametrize(
    "first", [["invalid", False, 1], ["probes", False, 1], ["cpu", True, 1]]
)
def test_a_retry_can_be_feasible_with_early_medians(first):
    calls = [first, ["probes", True, 2]]
    result = evaluate("base", calls, GOLD, GOLD)
    assert result["loss"] == "first"
    assert result["grades"] == ["unsupported", "unsupported", "correct"]
    assert evaluate("median", calls, GOLD, GOLD)["ok"]


def test_duplicate_or_parallel_receipts_do_not_imply_serial_evidence():
    assert (
        evaluate("base", [ORDERS, ["orders", True, 2]], GOLD, GOLD)["loss"] == "second"
    )
    assert evaluate("base", [ORDERS, ORDERS], GOLD, GOLD)["loss"] == "batch"
    for calls in ([PROBES, ["cpu", True, 1]], [["cpu", True, 1], PROBES]):
        assert evaluate("base", calls, GOLD, GOLD)["loss"] == "batch"
        assert evaluate("median", calls, GOLD, GOLD)["loss"] == "none"


def test_all_two_query_prefixes_against_enumerated_completions():
    choices = [
        ("cpu", True),
        ("orders", True),
        ("probes", True),
        ("orders", False),
        ("probes", False),
        ("invalid", False),
    ]
    for arm in ("base", "median"):

        def sufficient(pages, arm=arm):
            return "probes" in pages and ("orders" in pages or arm == "median")

        for size in (0, 1, 2):
            for seq in product(choices, repeat=size):
                calls = [[page, ok, i] for i, (page, ok) in enumerate(seq, 1)]
                result = evaluate(arm, calls, GOLD, GOLD)
                pages = [page for page, ok in seq if ok]
                assert result["ok"] == result["enough"] == sufficient(pages)
                loss = "none" if result["ok"] else "submit"
                for i in range(1, size + 1):
                    prefix = [page for page, ok in seq[:i] if ok]
                    options = product(("orders", "probes"), repeat=2 - i)
                    if not any(sufficient(prefix + list(end)) for end in options):
                        loss = "first" if i == 1 else "second"
                        break
                assert result["loss"] == loss


@pytest.mark.parametrize(
    "bad",
    [
        None,
        {},
        [1],
        ["probes"],
        [("orders", True, 1)],
        [["probes", 1, 1]],
        [["cpu", False, True]],
        [["invalid", True, 1]],
        [["orders", True, 2]],
        [["orders", True, 0]],
        [["unknown", True, 1]],
        [PROBES, ["orders", True, 3]],
        [PROBES, ["orders", True, 0]],
        [PROBES, ORDERS, ORDERS],
        [[[], True, 1]],
    ],
)
def test_bad_calls_are_rejected_even_if_answer_is_missing(bad):
    with pytest.raises(ValueError):
        evaluate("base", bad, None, GOLD)


@pytest.mark.parametrize(
    "bad",
    [
        [],
        None,
        ["no", "A", "A"],
        ["yes", "yes", "no"],
        ["no", True, "T"],
        ["no", "yes", {}],
        ["yes", "yes", "K"],
        tuple(GOLD),
    ],
)
def test_bad_decisions(bad):
    with pytest.raises(ValueError):
        evaluate("base", [], None, bad)
    if bad is not None:
        with pytest.raises(ValueError):
            evaluate("base", [], bad, GOLD)


def test_invalid_arm_or_unknown_reference():
    with pytest.raises(ValueError):
        evaluate("other", [], GOLD, GOLD)
    for i in range(3):
        bad = GOLD.copy()
        bad[i] = "unknown"
        with pytest.raises(ValueError):
            evaluate("median", [], GOLD, bad)
