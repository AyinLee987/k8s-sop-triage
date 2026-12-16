"""Paired, entirely synthetic GET /cart pages. No log tool or recorded reply is needed."""

import json
from copy import deepcopy

import pytest
from test_cart_exclusion_retry import close_window, sample
from test_cart_rpc_rejection import CONVERT, PRIVATE, QUOTE, _pair
from test_log_funnel import POD, page
from test_visible_failures import CODE, METHOD, PATH, REQ, STAMP

_NARROW = r"health|\bPiNg\b"


def _error(**changes):
    error, _ = _pair(QUOTE)
    return {**error, REQ: "synthetic-0", **changes}


def _retry(
    rows, *, total=3, matched=3, excluded=None, available=None, limit=3, include="request complete|rpc error"
):
    if available is None:
        available = len(rows)
    if excluded is None:
        excluded = matched - available
    params, body = page(
        total=total,
        matched=matched,
        excluded=excluded,
        available=available,
        limit=limit,
        include=include,
        exclude=_NARROW,
        window=False,
    )
    footer = body.split("\n", min(available, limit or available))[-1]
    lines = [row if isinstance(row, str) else json.dumps(row) for row in rows]
    return close_window(params, "\n".join([*lines, footer]), clock="2026-01-02T14:03:01Z")


def pair_pages():
    """One old unpaired completion and a new quote error for the very same request."""
    first = sample()
    old = first[1].splitlines()[0]
    return first, _retry([_error(), old])


def _compare(first, second):
    from triage.cart_retry_evidence import compare

    before = deepcopy((first, second))
    result = compare(*first, *second)
    assert (first, second) == before
    if result is not None:
        text = json.dumps(result, allow_nan=False)
        for private in (
            POD,
            PRIVATE,
            "synthetic-",
            "private-browser",
            "other-browser",
            STAMP,
            "2026-01-02",
            "health",
            "request complete",
            "http.req.id",
            "rpc error",
            "exclude_filter",
            "LOG QUERY METADATA",
        ):
            assert private not in text
    return result


def _expect(first, second, *, added=1, prior=1, resolved=0, conflicts=0):
    result = _compare(first, second)
    assert isinstance(result, dict)
    counts = {
        "added_rows": added,
        "prior_unpaired": prior,
        "resolved": resolved,
        "unresolved": prior - resolved - conflicts,
        "conflicts": conflicts,
    }
    for key, expected in counts.items():
        assert type(result[key]) is int and result[key] == expected
    return result


@pytest.mark.parametrize("crlf", [False, True])
def test_same_window_narrows_one_exclusion_and_recovers_an_ordered_quote_error(crlf):
    first, (params, body) = pair_pages()
    assert params == {**first[0], "exclude_filter": _NARROW}
    assert body.splitlines()[1] == first[1].splitlines()[0]
    if crlf:
        body = body.replace("\n", "\r\n")
    result = _expect(first, (params, body), resolved=1)
    assert result["by_rpc"] == {"shippingservice.GetQuote": 1}


def test_reopening_does_not_guarantee_new_evidence():
    first = sample()
    _expect(first, _retry([first[1].splitlines()[0]]), added=0)


def test_added_row_count_is_distinct_from_old_requests_resolved():
    first = sample()
    old = first[1].splitlines()[0]
    other = _error(**{REQ: "synthetic-other"})
    _expect(first, _retry([other, old]))
    _expect(first, _retry([other, _error(), old]), added=2, resolved=1)


@pytest.mark.parametrize(
    "changes",
    [
        {"session": "other-browser"},
        {METHOD: "POST"},
        {PATH: "/"},
    ],
)
def test_identity_conflict_withdraws_the_preserved_completion(changes):
    first = sample()
    old = first[1].splitlines()[0]
    _expect(first, _retry([_error(**changes), old]), conflicts=1)


def test_two_different_errors_for_one_request_are_a_conflict_not_two_resolutions():
    first = sample()
    old = first[1].splitlines()[0]
    _expect(first, _retry([_error(), _error(error=CONVERT), old]), added=2, conflicts=1)


def test_conflict_is_local_and_all_old_completions_are_accounted_for():
    first = sample(limit=5, available=3, removed=2)
    a, b, c = first[1].splitlines()[:3]
    conflict = _error(**{REQ: "synthetic-1", "session": "other-browser"})
    second = _retry([_error(error=CONVERT), a, conflict, b, c], total=5, matched=5, limit=5)
    result = _expect(first, second, added=2, prior=3, resolved=1, conflicts=1)
    assert result["by_rpc"] == {"currencyservice.Convert": 1}


@pytest.mark.parametrize(
    "changes",
    [
        {"timestamp": STAMP + "042000001Z"},
        {"timestamp": STAMP + "029Z"},
        {"severity": "info"},
        {CODE: 503},
        {"error": "shopping failed: rpc error: code = Unavailable desc = " + PRIVATE},
    ],
)
def test_an_error_row_inside_the_query_window_is_not_necessarily_a_pair(changes):
    first = sample()
    old = first[1].splitlines()[0]
    _expect(first, _retry([_error(**changes), old]))


def test_display_order_is_required_even_when_timestamps_match_the_request():
    first = sample()
    old = first[1].splitlines()[0]
    _expect(first, _retry([old, _error()]))
    _expect(first, _retry([_error(timestamp=STAMP + "029000001Z"), old]), resolved=1)


@pytest.mark.parametrize(
    "change",
    [
        {"exclude_filter": "health"},
        {"exclude_filter": r"health|\bping\b"},
        {"exclude_filter": r"\bPiNg\b|health"},
        {"filter": None},
        {"pod_name": "frontend-other"},
        {"namespace": "other"},
        {"start_time": "2026-01-02T14:00:01Z"},
        {"end_time": "2026-01-02T14:02:01Z"},
        {"limit": 4},
        {"limit": 3.0},
        {"extra": None},
    ],
)
def test_retry_must_use_exact_candidate_arguments(change):
    first, (params, body) = pair_pages()
    assert _compare(first, ({**params, **change}, body)) is None


@pytest.mark.parametrize(
    "options",
    [
        {"removed": 0},
        {"exclude": "health|quote"},
        {"exclude": "health|PiNg|PING"},
        {"include": "request complete"},
        {"closed": False},
        {"limit": 2},
        {"limit": None},
    ],
)
def test_first_page_must_have_qualified_for_the_ping_proposal(options):
    first = sample(**options)
    assert _compare(first, pair_pages()[1]) is None


@pytest.mark.parametrize("side", [0, 1])
@pytest.mark.parametrize("damage", ["footer", "pod", "range", "excluded", "display"])
def test_invalid_footer_on_either_page_withholds_the_comparison(side, damage):
    pages = list(pair_pages())
    params, body = pages[side]
    changed = {
        "footer": body.rsplit("LOG QUERY METADATA", 1)[0],
        "pod": body.replace(POD, "frontend-other"),
        "range": body.replace(params["end_time"], "2026-01-02T14:02:01Z"),
        "excluded": body.replace("Excluded: ", "Excluded: 9"),
        "display": body.replace("Showing all ", "Showing all 9"),
    }[damage]
    assert changed != body
    pages[side] = params, changed
    assert _compare(*pages) is None


@pytest.mark.parametrize(
    "change",
    [
        {"timestamp": "2026-01-02T13:59:59Z"},
        {"timestamp": "2026-01-02T14:02:01Z"},
        {"pod": "frontend-other"},
        {"namespace": "other"},
    ],
)
def test_newly_visible_event_must_belong_to_the_same_origin_and_window(change):
    first = sample()
    old = first[1].splitlines()[0]
    assert _compare(first, _retry([_error(**change), old])) is None


@pytest.mark.parametrize("damage", ["lost", "reserialized", "reordered", "multiplicity"])
def test_every_old_line_must_survive_in_order_with_original_bytes(damage):
    params, body = sample(available=2, removed=1)
    a, b = body.splitlines()[:2]
    if damage == "multiplicity":
        body = body.replace(b, a)
        updated = [_error(), a]
    elif damage == "lost":
        updated = [_error(), b]
    elif damage == "reserialized":
        rewritten = json.dumps(json.loads(a), sort_keys=True)
        assert rewritten != a
        updated = [_error(), rewritten, b]
    else:
        updated = [_error(), b, a]
    assert _compare((params, body), _retry(updated)) is None


@pytest.mark.parametrize("suffix", [" ping", " /PING", " a-ping-1", " unhealthy", " HEALTH"])
def test_new_rows_cannot_contain_terms_still_excluded_by_the_narrower_filter(suffix):
    first = sample()
    old = first[1].splitlines()[0]
    assert _compare(first, _retry([_error(error=QUOTE + suffix), old])) is None


@pytest.mark.parametrize(
    "reason",
    ["rpc error: code = Unavailable desc = ordinary", "failed to get shipping quote without an RPC marker"],
)
def test_an_added_line_must_match_the_include_and_the_old_ping_exclusion(reason):
    first = sample()
    old = first[1].splitlines()[0]
    assert _compare(first, _retry([_error(error=reason), old])) is None


def test_counts_can_lose_excluded_rows_outside_the_window_but_cannot_invent_rows():
    first = sample(earlier=1)
    old = first[1].splitlines()[0]
    rows = [_error(), old]
    _expect(first, _retry(rows, total=4, matched=4, excluded=0), resolved=1)
    assert _compare(first, _retry(rows, total=4, matched=4, excluded=2)) is None
    assert _compare(first, _retry(rows, total=4, matched=3, excluded=1)) is None
    assert _compare(first, _retry(rows, total=5, matched=4, excluded=1)) is None


def test_hidden_remainder_is_not_a_full_comparison_even_if_the_old_completion_is_visible():
    first = sample(earlier=1)
    old = first[1].splitlines()[0]
    second = _retry(
        [_error(**{REQ: "synthetic-other"}), _error(), old],
        total=4,
        matched=4,
        available=4,
        excluded=0,
        limit=3,
    )
    assert _compare(first, second) is None
