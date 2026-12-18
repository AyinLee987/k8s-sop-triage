"""A linked but disqualified frontend page may only contradict an admitted request."""

import json
from copy import deepcopy

import pytest
from test_log_claim import _answer, _read
from test_log_recheck import INCLUDE, POD, _row
from test_visible_failures import CODE, PATH, REQ, pair

from triage import cart_request_review as index
from triage import tool_coach

_WHEN = "2025-12-31T23:58:30.123Z"
_ERROR, _DONE = pair("private-request", **{PATH: "/cart", "timestamp": _WHEN, "extra": INCLUDE})
_ERROR.update({PATH: "/cart", "timestamp": "2025-12-31T23:58:30.122Z"})
_OTHER = {**_DONE, REQ: "private-other"}
_OUTSIDE = {**_OTHER, "timestamp": "2025-12-31T23:59:00.001Z"}


def _page(*rows, **options):
    params, template = _row(limit=8, **options)
    footer = template.split("\n", 1)[1]
    for label in ("before filtering: ", "Matched: ", "Showing all "):
        footer = footer.replace(label + "1", label + str(len(rows)))
    lines = [r if isinstance(r, str) else json.dumps(r) for r in rows]
    return params, "\n".join([*lines, footer])


@pytest.mark.parametrize("first", [False, True])
@pytest.mark.parametrize("compact", [False, True])
@pytest.mark.parametrize("bad", [_OUTSIDE, {**_OTHER, "container": "sidecar"}, {**_OTHER, "pod": "other"}])
def test_conflicting_completion_vetoes_in_either_order(first, compact, bad):
    good = _page(_DONE)
    peer = _page({**_DONE, CODE: 200}, bad, compact=compact)
    data = _answer([peer], [good]) if first else _answer([good], [peer])
    source = 2 if first else 1
    assert _read(_answer([good]))["witness"] == {"turn": 1, "issued": 1, "completion_line": 1}
    assert _read(data, source) is None
    if not compact:
        view = index.review(data[:-1])
        assert view["verified_frontend_pages"] == 1 and not view["requests"]


def test_veto_withdraws_only_one_request_and_cannot_change_an_earlier_prefix():
    data = _answer([_page(_DONE, _OTHER)], [_page({**_DONE, CODE: 200}, {**_OUTSIDE, REQ: "late"})])
    before = deepcopy(data)
    early = index.review(data[:2])
    assert early["distinct_requests"] == 2
    assert _read(data)["witness"] == {"turn": 1, "issued": 1, "completion_line": 2}
    view = index.review(data[:-1])
    assert view["outcomes"] == {"unresolved_500": 1}
    assert "private" not in repr(view)
    assert index.review(data[:2]) == early and data == before


@pytest.mark.parametrize("target", [_DONE, {**_OTHER, CODE: 200}])
def test_duplicate_or_unrelated_rows_do_not_poison_a_good_page(target):
    data = _answer([_page(_DONE)], [_page(target, _OUTSIDE)])
    assert _read(data)["witness"]["issued"] == 1
    assert index.review(data[:-1]) == index.review(data[:2])
    arrivals = tool_coach._arrivals(data[:-1], latest_only=False)
    assert index._read_pages(arrivals) == index._read_pages(arrivals[:1])


def test_rejected_page_never_supplies_a_witness_or_fills_a_missing_error():
    peer = _page(_ERROR, _DONE, _OUTSIDE)
    data = _answer([peer])
    assert _read(data) is None
    assert index.review(data[:-1])["verified_frontend_pages"] == 0
    assert index._page(data[0]["tool_calls"][0], data[1]) is None
    data = _answer([_page(_DONE)], [peer])
    assert index.gaps(data[:-1]) == index.gaps(data[:2])
    assert index.gaps(data[:-1])[0]["state"] == "no_visible_error"


def test_error_can_contradict_success_but_never_become_a_positive_fact():
    data = _answer([_page({**_DONE, CODE: 200})], [_page(_ERROR, _OUTSIDE)])
    assert index.review(data[:2])["outcomes"] == {"http_200": 1}
    assert index.review(data[:-1])["requests"] == []
    arrivals = tool_coach._arrivals(data[:-1], latest_only=False)
    assert index._read_pages(arrivals)[1] == index._read_pages(arrivals[:1])[1]


@pytest.mark.parametrize(
    "damage", ["echo", "metadata", "footer", "counts", "status", "multi", "foreign", "ambiguous", "prefix"]
)
def test_damaged_or_foreign_peer_cannot_veto(damage):
    extra = ["other/server: private"] if damage == "prefix" else []
    params, body = _page({**_DONE, CODE: 200}, _OUTSIDE, *extra, multi=damage == "multi")
    if damage in ("foreign", "ambiguous"):
        params["pod_name"] = "cartservice-test" if damage == "foreign" else "frontend-cartservice-test"
        body = body.replace(POD, params["pod_name"])
    data = _answer([_page(_DONE)], [(params, body)])
    reply = data[-2]
    if damage == "status":
        reply["status"] = "error"
    for key, old, new in [
        ("echo", POD, "frontend-elsewhere"),
        ("metadata", "private-2", "private-3"),
        ("footer", "- Pod: " + POD, "- Pod: frontend-elsewhere"),
        ("counts", "Showing all 2", "Showing all 3"),
    ]:
        if damage == key:
            assert old in reply["content"]
            reply["content"] = reply["content"].replace(old, new, 1)
    assert _read(data)["witness"]["issued"] == 1
    assert index.review(data[:-1]) == index.review(data[:2])
