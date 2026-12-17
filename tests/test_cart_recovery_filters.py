"""Never run saved filters or use a convenient earlier clock to validate a reply."""

import pytest
from test_cart_exclusion_retry import sample
from test_cart_experiment import tagged
from test_cart_hint_order import _conversation, _parallel
from test_cart_hint_recovery import _archive, _audit, _changed_window, _one, _open
from test_cart_retry_evidence import _error, pair_pages
from test_visible_failures import REQ

from triage import cart_focus


@pytest.mark.parametrize(
    "include",
    [
        r"^not-this-id$",
        r"\brequest complete\b",
        r'"http\.resp\.status":200',
        r"cartservice\.GetCart",
        r"request complete$",
        r".*",
        r"rpc error|[",
    ],
)
def test_unproved_inclusion_is_not_a_verified_alternate_lookup(include):
    first, _ = pair_pages()
    next_page = _open(_error(), first[1].splitlines()[0], include=include)
    row = _one(_archive(first, next_page))
    assert row["state"] == "unverified" and "evidence" not in row


@pytest.mark.parametrize("include", [None, "rpc error|request complete", "rpc error|http.resp.status"])
def test_positive_witness_on_both_rows_is_sufficient(include):
    first, _ = pair_pages()
    next_page = _open(_error(), first[1].splitlines()[0], include=include)
    row = _one(_archive(first, next_page))
    assert row["state"] == "recovered" and row["evidence"]["method"] == "other"


@pytest.mark.parametrize(
    "exclude,expected",
    [
        (r"health|\bPiNg\b|shipping", "unverified"),
        (r"\bshipping\b", "unverified"),
        (r"(?i)shipping", "unverified"),
        ("shipping", "unverified"),
        ("health|readiness", "recovered"),
    ],
)
def test_changed_exclusion_needs_a_known_predicate(exclude, expected):
    first, (args, body) = pair_pages()
    second = ({**args, "exclude_filter": exclude}, body.replace(args["exclude_filter"], exclude))
    assert _one(_archive(first, second))["state"] == expected


@pytest.mark.parametrize("events", [False, True])
@pytest.mark.parametrize("scope", ["one", "all", "different", "wider"])
def test_id_queries_must_be_derivable_from_the_hinted_page(scope, events):
    first = sample(limit=4, available=2, removed=2)
    a, b = first[1].splitlines()[:2]
    indices = {"one": [0], "all": [0, 1], "different": [1], "wider": [0, 1, 2]}[scope]
    expr = cart_focus._pattern([f"synthetic-{i}" for i in indices])
    if events:
        expr = cart_focus._events_pattern(expr)
    lines = [_error(), a]
    if scope == "all":
        lines.extend([_error(**{REQ: "synthetic-1"}), b])
    second = _open(*lines, limit=4, include=expr)
    rows = _audit(_archive(first, second))
    expected = {"one": ["recovered", "unresolved"], "all": ["recovered"] * 2}.get(
        scope, ["unverified", "unresolved"]
    )
    assert [r["state"] for r in rows] == expected
    assert all(r["evidence"]["method"] == "other" for r in rows if "evidence" in r)


@pytest.mark.parametrize(
    "extra,events,expected",
    [
        ({REQ: "synthetic-0", "message": "business"}, False, "recovered"),
        (
            {REQ: "synthetic-0", "message": "business", "nested": {"message": "request error"}},
            True,
            "unverified",
        ),
        ({REQ: "different", "message": "business", "nested": {REQ: "synthetic-0"}}, False, "unverified"),
        ({REQ: "different", "message": "request started", "nested": {REQ: "synthetic-0"}}, True, "unverified"),
        ("not json", False, "unverified"),
    ],
)
def test_check_all_top_level_ids_and_events_including_non_witness_rows(extra, events, expected):
    first, _ = pair_pages()
    expr = cart_focus._pattern(["synthetic-0"])
    if events:
        expr = cart_focus._events_pattern(expr)
    second = _open(_error(), first[1].splitlines()[0], extra, include=expr)
    assert _one(_archive(first, second))["state"] == expected


@pytest.mark.parametrize("order", ["early", "late", "parallel", "delayed", "different_window", "equal"])
def test_a_later_visible_clock_can_veto_earlier_matching_hints(order):
    first, second = pair_pages()
    late = first[0], first[1].replace("14:03:00Z", "14:05:00Z")
    data = tagged(first, late, second)
    if order == "early":
        data = tagged(late, first, second)
    elif order == "parallel":
        _parallel(data, 2)
    elif order == "delayed":
        a, left, b, right, c, reply, final = data["messages"]
        _conversation(data, a, left, b, c, right, reply, final)
    elif order == "different_window":
        data = tagged(first, _changed_window(late), second)
    elif order == "equal":
        same = first[0], first[1].replace("14:03:00Z", "14:03:01Z")
        data = tagged(first, same, second)
    row = _one(data)
    if order in ("early", "late"):
        assert row["state"] == "unverified" and "evidence" not in row
    else:
        assert row["state"] == "recovered" and row["evidence"]["hint_call"] == 1


@pytest.mark.parametrize("indices,ok", [((0, 1), True), ((1, 2), False), ((0, 2), False)])
def test_only_exact_derived_event_batch_is_a_verified_multi_request_subset(indices, ok):
    first = sample(limit=6, available=3, removed=3)
    rows = first[1].splitlines()
    ids = [f"synthetic-{i}" for i in indices]
    expr = cart_focus._events_pattern(cart_focus._pattern(ids))
    returned = []
    for i in indices:
        returned.extend([_error(**{REQ: f"synthetic-{i}"}), rows[i]])
    result = _audit(_archive(first, _open(*returned, limit=6, include=expr)))
    for i, row in enumerate(result):
        if i not in indices:
            assert row["state"] == "unresolved"
        else:
            assert row["state"] == ("recovered" if ok else "unverified")
