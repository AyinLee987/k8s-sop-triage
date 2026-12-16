"""Check what can be inferred at a submission, with no access to the hidden pages."""

from copy import deepcopy

import pytest
from test_business_timing_pairs_capture import manifest
from test_business_timing_shortcut import matched

from experiments.business import timing_coach as coach
from experiments.business import timing_drafts as drafts
from experiments.business import timing_pairs as pairs
from experiments.business import timing_pairs_capture as capture

KEY = "a" * 32


def evidence(name, pages):
    values = next(capture.bands(row["sample"]) for row in manifest().values() if row["target"] == name)
    return [(KEY, p, values[p]) for p in pages]


@pytest.mark.parametrize("order", [("client", "server"), ("server", "client")])
@pytest.mark.parametrize("target", pairs.HYPOTHESES)
def test_all_proposals_against_all_actual_prefixes(target, order):
    # Derive compatible alternatives directly from independently measured test fixtures.
    pages = ("initial", *order, "residual")
    current = evidence(target, pages)
    examples = {row["target"]: capture.bands(row["sample"]) for row in manifest().values()}
    for count in range(1, len(pages) + 1):
        receipts = current[:count]
        visible = {p: d for _, p, d in receipts}
        compatible = [k for k, task in examples.items() if all(task[p] == v for p, v in visible.items())]
        unique = len(compatible) == 1
        assert target in compatible
        for proposal, task in examples.items():
            check = coach.review(KEY, receipts, proposal)
            assert check.submitted_at == count and check.remaining == len(compatible)
            assert check.excluded_at == next((i for i, (_, p, v) in enumerate(receipts) if task[p] != v), None)
            assert check.unique == (target if unique else None)
            assert check.status == (
                "contradicted" if proposal not in compatible else "supported" if unique else "premature"
            )
            assert set(check.hint()) == {"status", "remaining", "submitted_at", "excluded_at", "next_page"}
            assert "unique" not in repr(check)
            if unique:
                assert check.next_page is None
            else:
                assert check.next_page not in visible
                assert check.next_page in ("client", "server") if count < 3 else check.next_page == "residual"
        withheld = coach.review(KEY, receipts, None)
        assert withheld.status == ("withheld" if unique else "unresolved")


def test_no_lookahead_and_no_silent_correction():
    initial = {"client_total": "long", "handler": "long"}
    original = deepcopy(initial)
    draft = drafts.propose(KEY, initial, lambda p: pytest.fail(f"peeked {p}"), "client_first")
    assert draft.proposal == "handler" and draft.check.status == "premature"
    assert draft.check.remaining == 6 and draft.check.next_page == "client"
    assert draft.check.unique is None and draft.receipts == ((KEY, "initial", original),)
    assert initial == original


def test_prior_contradiction_is_not_overwritten_by_later_pages():
    receipts = evidence("client_before+handler", ("initial", "client", "server", "residual"))
    check = coach.review(KEY, receipts, "handler")
    assert check.excluded_at == 1 and check.submitted_at == 4
    assert check.unique == "client_before+handler"
    assert "handler" not in str(check.hint())


@pytest.mark.parametrize(
    "bad",
    [
        [],
        [("wrong", "initial", {})],
        [{}],
        [("a",)],
        [(KEY, "client", {})],
        [(KEY, "initial", None)],
        [(KEY, "initial", {"client_total": "long", "handler": "long", "extra": 1})],
        [(KEY, "initial", {"client_total": 1, "handler": "long"})],
        [(KEY, "initial", {"client_total": "long", "handler": "long"})] * 2,
        evidence("handler", ("initial", "residual")),
        evidence("normal", ("initial", "client", "client")),
        evidence("handler", ("initial", "server", "residual")),
        evidence("handler", ("initial",)) + [("b" * 32, "client", {})],
    ],
)
def test_refuse_mixed_or_malformed_receipts(bad):
    with pytest.raises(ValueError):
        coach.review(KEY, bad, "normal")


@pytest.mark.parametrize("key,draft", [("b", None), (KEY, "network"), (KEY, False), (KEY, []), (KEY, "T00")])
def test_closed_vocabulary(key, draft):
    with pytest.raises(ValueError):
        coach.review(key, evidence("normal", ("initial",)), draft)


@pytest.mark.parametrize("value,status", [("uncertain", "incomplete"), ("short", "inconsistent")])
def test_no_advice_out_of_contract(value, status):
    receipts = evidence("handler", ("initial", "client"))
    receipts[0][2]["client_total"] = value
    check = coach.review(KEY, receipts, "client_before")
    assert check.status == status and check.excluded_at is None
    assert check.unique is None and check.next_page is None


@pytest.mark.parametrize("paired", [True, False])
def test_replayed_audit_and_suggestions(tmp_path, paired):
    root = tmp_path / "run"
    capture.export(matched() if paired else manifest(), root, matched=paired)
    data = drafts.audit(root)["plans"]
    first, second = data["client_first"], data["server_first"]
    assert first["checks"]["premature"] == {"exact": 3, "partial": 7}
    assert second["checks"]["premature"] == {"exact": 3, "partial": 11}
    assert first["checks"]["withheld"] == {"abstained": 2}
    assert second["checks"]["withheld"] == {"abstained": 4}
    assert first["premature_after_queries"] == {"0": 6, "2": 4}
    assert second["premature_after_queries"] == {"0": 6, "1": 8}
    assert first["suggestions"] == {"client": 6, "server": 6, "residual": 4}
    assert second["suggestions"] == {"client": 14}
