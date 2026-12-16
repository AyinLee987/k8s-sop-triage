"""Separate incomplete log pairs, filter risk and actual removal counts."""

import json
from copy import deepcopy

import pytest
from test_cart_exclusion_guards import params
from test_cart_reply_guards import _raw
from test_cart_rpc_rejection import CART, CONVERT, PRIVATE, QUOTE, _pair
from test_log_funnel import POD, page
from test_log_funnel import STAMP as CLOCK
from test_visible_failures import METHOD, PATH, REQ

from scripts import cart_exclusion_review
from triage import cart_exclusion as exclusion
from triage import log_funnel


def example(*items, exclude="health|ping", omitted=0, removed=1):
    """A synthetic response with complete counters and no invisible input."""
    if not items:
        error, done = _pair(CART)
        items = ({**error, REQ: "other", PATH: "/"}, {**error, REQ: "third", PATH: "/product/ABCDE12345"}, done)
    shown = len(items)
    available = shown + omitted
    args, body = page(
        total=available + removed,
        matched=available + removed,
        excluded=removed,
        available=available,
        include=None,
        exclude=exclude,
        limit=shown,
        window=False,
    )
    footer = body.split("\n", shown)[-1].replace(CLOCK, "2026-01-02T14:02:00Z")
    return args, "\n".join([*(json.dumps(r) for r in items), footer])


@pytest.mark.parametrize(
    "excluded,match",
    [
        ("request error", 3),
        ("RPC Error", 3),
        ("request|unknown", 3),
        ("shipping cost", 1),
        ("prefix", 0),
        (" unimplemented", 0),
        ("unavailable", 0),
        ("request errorfailed", 0),
        ("cart: rpc error", 1),
        ("ping|shipping", 2),
    ],
)
def test_only_guaranteed_strings_and_no_guessed_rpc_description(excluded, match):
    result = exclusion.inspect(params(excluded))
    assert len(result["blocked"] if result else []) == match


def test_ambiguous_names_are_rejected():
    assert exclusion.inspect({**params(), "pod_name": "frontend-shippingservice-test"}) is None


@pytest.mark.parametrize("dropped", [0, 1, 3])
@pytest.mark.parametrize("omitted", [0, 2])
def test_removals_are_independent_of_gaps_and_display_cap(dropped, omitted):
    args, body = example(omitted=omitted, removed=dropped)
    result = exclusion.reply(args, body)
    assert result == {
        "counts": {
            "total": 3 + dropped + omitted,
            "matched": 3 + dropped + omitted,
            "excluded": dropped,
            "available": 3 + omitted,
            "shown": 3,
        },
        "unpaired": 1,
        "other_get_errors": {"home": 1, "product": 1},
    }
    for secret in (PRIVATE, "ABCDE12345", POD, "/product", "health", "private-browser"):
        assert secret not in json.dumps(result)


@pytest.mark.parametrize("reason", [QUOTE, CONVERT])
def test_incompatible_visible_rows_supersede_the_filter_diagnosis(reason):
    args, body = example(*_pair(reason))
    assert exclusion.inspect(args)
    assert log_funnel.filtering(args, body)
    assert exclusion.reply(args, body) is None


def test_unaffected_cart_failure_is_still_possible():
    result = exclusion.reply(*example(*_pair(CART)))
    assert result["counts"]["shown"] == 2 and "unpaired" not in result


@pytest.mark.parametrize(
    "patch", [{PATH: "/private"}, {METHOD: "POST"}, {"error": None}, {"error": ""}, {"severity": "debug"}]
)
def test_unrelated_or_invalid_errors_cannot_gain_a_route_label(patch):
    error, done = _pair(CART)
    assert (
        exclusion.reply(*example({**error, REQ: "private", PATH: "/", **patch}, done))["other_get_errors"] == {}
    )


def test_duplicates_and_disagreements_can_never_boost_the_non_cart_count():
    error, done = _pair(CART)
    home = {**error, REQ: "private", PATH: "/"}
    assert exclusion.reply(*example(home, home, done))["other_get_errors"] == {"home": 1}
    assert (
        exclusion.reply(*example(home, {**home, PATH: "/product/AA12345678"}, done))["other_get_errors"] == {}
    )


@pytest.mark.parametrize(
    "old,new",
    [
        ("Excluded: 1 logs", "Excluded: 2 logs"),
        ("Remaining: 3 logs", "Remaining: 2 logs"),
        ("health|ping", "health"),
        ("Total logs found before filtering: 4", "Total logs found before filtering: 99"),
        ("- Namespace: boutique", "- Namespace: unknown"),
        ("- Log source:", "- Container(s): Multiple containers\n- Log source:"),
        ("Showing all 3", "Showing all 2"),
    ],
)
def test_unknown_or_contradictory_filter_counts_prevent_a_reply_claim(old, new):
    args, body = example()
    assert old in body
    assert exclusion.reply(args, body.replace(old, new, 1)) is None


def test_exclusion_is_not_the_difference_between_matched_and_available():
    args, body = page(exclude="health|ping")
    assert log_funnel.filtering(args, body) == {
        "total": 1200,
        "matched": 120,
        "excluded": 8,
        "available": 32,
        "shown": 1,
    }
    assert log_funnel.filtering(args, body.replace("Matched: 120", "Matched: 35")) is None
    assert log_funnel.filtering(args, None) is None
    assert log_funnel.filtering({}, body) is None


def test_historical_audit_requires_the_visible_message_and_archived_result_to_agree():
    raw = _raw(example())
    original = deepcopy(raw)
    states, rows = cart_exclusion_review.audit(raw)
    assert raw == original and states == {"risk": 1}
    (item,) = rows
    assert item["call"] == item["turn"] == 1 and item["visible_from"] == 2
    assert item["ping_overlap"] and item["reply"] == exclusion.reply(*example())
    raw["tool_calls"][0]["result"]["data"] = "unrelated"
    _, (row,) = cart_exclusion_review.audit(raw)
    assert row["blocked"] == item["blocked"] and "reply" not in row


def test_only_supplied_parameters_in_scope_contribute_to_the_denominator():
    raw = _raw(example(), example(exclude=None, removed=0), example(exclude="h.*"), example(exclude="/ping"))
    states, rows = cart_exclusion_review.audit(raw)
    assert states == {"risk": 1, "unsupported": 1, "no_exclusion": 1, "no_error_prefix_overlap": 1}
    assert len(rows) == 1 and rows[0]["call"] == 1
    with pytest.raises(ValueError):
        cart_exclusion_review.audit({**raw, "num_compactions": 1})


def test_review_never_replaces_a_previous_file(tmp_path, monkeypatch, capsys):
    out = tmp_path / "risk.json"
    report = {"summary": {"runs": 1}, "observations": cart_exclusion_review.audit(_raw(example()))[1]}
    monkeypatch.setattr(cart_exclusion_review, "reproduce", lambda: report)
    assert cart_exclusion_review.main(["--out", str(out)]) == 0
    assert json.loads(capsys.readouterr().out) == report["summary"]
    with pytest.raises(SystemExit):
        cart_exclusion_review.main(["--out", str(out)])
    assert json.loads(out.read_bytes()) == report


@pytest.mark.parametrize(
    "label", ["other-pod/server: ", "frontend-test-private/sidecar: ", "- Container: sidecar "]
)
def test_foreign_origin_cannot_contribute_even_just_counts(label):
    args, body = example()
    assert log_funnel.filtering(args, label + body)
    assert exclusion.reply(args, label + body) is None


def test_wrong_namespace_in_one_completion_prevents_even_a_count_claim():
    _, done = _pair(CART)
    args, body = example({**done, "namespace": "elsewhere"})
    assert exclusion.reply(args, body) is None


def test_literal_include_must_retain_each_visible_line():
    args, body = page(include="only-unseen-marker", exclude="health|ping")
    assert log_funnel.filtering(args, body)
    assert exclusion.reply(args, body) is None
    args, body = page(include="other|PRIVATE-pattern", exclude="health|ping")
    assert exclusion.reply(args, body)
