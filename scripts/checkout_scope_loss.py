"""R187. Locate the first loss of a feasible two-page checkout handoff."""

from itertools import groupby
from operator import itemgetter

PAGES = ("orders", "probes", "cpu", "invalid")
CHECKS = ("A", "B", "L", "M", "T", "P", "X", "Q", "none")
CLAIMS = (("yes", "no"), ("yes", "no"), CHECKS)
BUDGET = 2


def _validate_choices(values, *, allow_unknown):
    if type(values) is not list or len(values) != len(CLAIMS):
        raise ValueError("expected two route judgments and a probe judgment")
    for value, valid in zip(values, CLAIMS, strict=True):
        if type(value) is not str or not (
            value in valid or (allow_unknown and value == "unknown")
        ):
            raise ValueError("invalid checkout judgment")


def _validate_calls(calls):
    if type(calls) is not list or len(calls) > BUDGET:
        raise ValueError("invalid checkout query budget")
    last = 0
    for call in calls:
        if type(call) is not list or len(call) != 3:
            raise ValueError("invalid receipt")
        page, ok, batch = call
        if (
            type(page) is not str
            or page not in PAGES
            or type(ok) is not bool
            or (ok and page == "invalid")
        ):
            raise ValueError("invalid page or result")
        if type(batch) is not int or batch < 1 or not last <= batch <= last + 1:
            raise ValueError("invalid checkout batch order")
        last = batch


def _grade(choice, truth, supported):
    if choice == "unknown":
        return "unknown"
    if not supported:
        return "unsupported"
    return "correct" if choice == truth else "wrong"


def evaluate(arm, calls, answer, expected):
    """Score observed decisions, including any unsupported lucky guesses.

    We test reachability only between batches. One successful orders page
    supports both routes and a probes page is required even to report none.
    """
    if type(arm) is not str or arm not in ("base", "median"):
        raise ValueError("invalid checkout arm")
    _validate_calls(calls)
    _validate_choices(expected, allow_unknown=False)
    if answer is not None:
        _validate_choices(answer, allow_unknown=True)

    needed = {"probes"} if arm == "median" else {"orders", "probes"}
    loss = None
    left = BUDGET
    for batch, group in groupby(calls, key=itemgetter(2)):
        receipts = list(group)
        left -= len(receipts)
        needed.difference_update(page for page, ok, _ in receipts if ok)
        if loss is None and len(needed) > left:
            loss = (
                "batch" if len(receipts) > 1 else ("first" if batch == 1 else "second")
            )

    if answer is None:
        return {
            "ok": False,
            "enough": not needed,
            "grades": ["missing"] * 3,
            "loss": "missing",
        }

    grades = [
        _grade(choice, truth, page not in needed)
        for choice, truth, page in zip(
            answer, expected, ("orders", "orders", "probes"), strict=True
        )
    ]
    passed = grades == ["correct"] * 3
    return {
        "ok": passed,
        "enough": not needed,
        "grades": grades,
        "loss": loss or ("none" if passed else "submit"),
    }
