"""A grouped lookup is scoped to one issuer. Each recovery still needs an exact pair."""

import json
import re

import pytest
from test_cart_gap_coach import filtered, prefix, together
from test_cart_rpc_review import example

from triage import cart_focus as focus

_REASON = "failed to get shipping quote: rpc error: code = Unavailable desc = test"


def requests():
    a = example(_REASON, "private-AA")
    b = example(_REASON, "private-aa")
    return a, b, filtered(a[1], b[1])


def test_lower_bound_and_explicit_limit():
    a, b, initial = requests()
    msgs = prefix(initial)
    assert focus.group_size(msgs, 1) == {"issued": 1, "targets": 2, "minimum": 4, "limit": 2, "too_small": True}
    assert focus.group_preview(msgs, 1) is None
    plan = focus.group_preview(msgs, 1, limit=4)
    assert plan.completion_lines == (1, 2) and plan.params["limit"] == 4
    assert "private" not in repr(plan)
    pattern = re.compile(plan.params["filter"], re.IGNORECASE)
    assert all(pattern.search(json.dumps(x)) for x in (*a, *b))
    for value in ("private-Aa", "private-AA2", "private-a", "private"):
        assert not pattern.search(json.dumps({"http.req.id": value}))


@pytest.mark.parametrize("cap", [1, True, 3, 4.0, "4", {}, -2])
def test_no_implicit_cap_override(cap):
    assert focus.group_preview(prefix(requests()[2]), 1, limit=cap) is None


def test_match_keeps_independent_evidence_positions_when_interleaved():
    a, b, initial = requests()
    msgs = prefix(initial)
    plan = focus.group_preview(msgs, 1, limit=4)
    later = filtered(b[0], a[0], b[1], a[1], include=plan.params["filter"])
    extra = prefix(initial, later)[2:]
    assert focus.link_group(msgs, 1, extra) is None
    assert focus.link_group(msgs, 1, extra, limit=5) is None
    result = focus.link_group(msgs, 1, extra, limit=4)
    assert result["unresolved"] == []
    assert [
        (r["line"], r["later"]["error_line"], r["later"]["completion_line"]) for r in result["recovered"]
    ] == [(1, 2, 4), (2, 1, 3)]
    assert "private" not in json.dumps(result)


def test_missing_error_remains_unresolved_and_unrelated_row_invalidates_the_page():
    a, b, initial = requests()
    msgs = prefix(initial)
    plan = focus.group_preview(msgs, 1, limit=4)
    for other in (a[1], example(_REASON, "another")[1]):
        later = filtered(a[0], a[1], b[1], other, include=plan.params["filter"])
        extra = prefix(initial, later)[2:]
        result = focus.link_group(msgs, 1, extra, limit=4)
        if other == a[1]:
            assert result["unresolved"] == [2]
            assert [r["line"] for r in result["recovered"]] == [1]
        else:
            assert result is None


def test_parallel_pages_do_not_supply_each_others_private_keys():
    a, b, first = requests()
    d = example(_REASON, "private-extra")
    msgs = together(first, filtered(a[1], d[1]))
    x = focus.group_preview(msgs, 1, limit=4)
    y = focus.group_preview(msgs, 2, limit=4)
    assert re.search(x.params["filter"], json.dumps(b[1]))
    assert not re.search(y.params["filter"], json.dumps(b[1]))
    assert not re.search(x.params["filter"], json.dumps(d[1]))
    assert re.search(y.params["filter"], json.dumps(d[1]))
    assert not focus.group_preview(msgs, 3, limit=4)


def test_excessive_filter_length_is_not_silently_truncated():
    rows = [example(_REASON, str(i) + "x" * 120)[1] for i in range(9)]
    msgs = prefix(filtered(*rows))
    assert focus.group_preview(msgs, 1, limit=60) is None
    assert focus.preview(msgs, 1, 1) is not None
