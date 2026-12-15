"""Synthetic client operations and unordered frontend completion logs."""

from copy import deepcopy
from itertools import permutations

import pytest

from triage.http_links import Hop, Request
from triage.http_receipts import digest
from triage.operation_log import link, project

PRODUCT = Hop("GET", "/product", 200)
ADD = Hop("POST", "/cart", 200)
DIRECT = Hop("POST", "/cart", 500)
REDIRECT = Hop("POST", "/cart", 302)
VIEW = Hop("GET", "/cart", 200)
FAILED_VIEW = Hop("GET", "/cart", 500)
ORDER = Hop("POST", "/cart/checkout", 200)


def token(n):
    return f"{n:064x}"


def completion():
    return {
        "message": "request complete",
        "http.req.id": "12345678-90ab-4cde-8fab-0123456789ab",
        "http.req.method": "GET",
        "http.req.path": "/cart",
        "http.resp.status": 500,
        "lab.operation": token(11),
    }


@pytest.mark.parametrize("hop", [PRODUCT, VIEW, FAILED_VIEW, DIRECT, REDIRECT, ORDER])
def test_project_allowlists_only_operation_response_and_hop(hop):
    row = completion()
    row["http.req.method"] = hop.method
    row["http.req.path"] = "/product/0PUK6V6EV0" if hop == PRODUCT else hop.route
    row["http.resp.status"] = hop.status
    expected = token(11), digest(row["http.req.id"]), hop
    assert project(row) == expected
    assert project(dict(row, session="private", other=object(), timestamp=[])) == expected


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("message", "request started"),
        ("lab.operation", token(0)),
        ("lab.operation", "private"),
        ("http.req.id", "private"),
        ("http.req.method", []),
        ("http.req.path", "/product"),
        ("http.req.path", "/product/private"),
        ("http.req.path", "/cart/checkout"),
        ("http.resp.status", 500.0),
        ("http.resp.status", "500"),
        ("http.resp.status", 302),
        ("http.resp.status", 503),
    ],
)
def test_project_rejects_invalid_and_missing_fields(field, value):
    row = completion()
    row[field] = value
    with pytest.raises(ValueError) as exc:
        project(row)
    assert "private" not in str(exc.value)
    del row[field]
    with pytest.raises(ValueError):
        project(row)


def task(n, *hops):
    return [
        dict(
            vars(hop),
            trace_id=token(10 * n),
            parent_span_id=token(10 * n + i),
            error=hop.status == 500,
            ms=10,
        )
        for i, hop in enumerate(hops, 1)
    ]


@pytest.mark.parametrize(
    ("client", "chain", "failure"),
    [
        (DIRECT, (DIRECT,), "direct_post"),
        (DIRECT, (REDIRECT, FAILED_VIEW), "redirect_get"),
        (ADD, (REDIRECT, VIEW), None),
    ],
)
def test_every_arrival_order_keeps_protocol_order_and_global_positions(client, chain, failure):
    tasks = [task(1, PRODUCT, client, ORDER), task(2, FAILED_VIEW)]
    rows = [(token(11), token(1), PRODUCT)]
    rows.extend((token(12), token(i), hop) for i, hop in enumerate(chain, 2))
    rows.extend([(token(13), token(4), ORDER), (token(21), token(5), FAILED_VIEW)])
    for ordering in permutations(rows):
        entries = list(ordering)
        saved = deepcopy((tasks, entries))
        requests, views = link(tasks, entries)
        assert saved == (tasks, entries)
        positions = [entries.index(row) for row in rows]
        assert requests == (
            Request(PRODUCT, (PRODUCT,), (positions[0],)),
            Request(client, chain, tuple(positions[1:-2])),
            Request(ORDER, (ORDER,), (positions[-2],)),
        )
        assert views == (Request(FAILED_VIEW, (FAILED_VIEW,), (positions[-1],)),)
        assert (requests[1].failure, views[0].failure) == (failure, "direct_get")
        assert all(token(i) not in repr((requests, views)) for i in (1, 10, 11, 12, 21))


def test_identical_client_results_can_have_different_failure_hops():
    tasks = [task(n, PRODUCT, DIRECT) for n in (1, 2)]
    entries = [
        (token(22), token(1), FAILED_VIEW),
        (token(11), token(2), PRODUCT),
        (token(21), token(3), PRODUCT),
        (token(12), token(4), DIRECT),
        (token(22), token(5), REDIRECT),
    ]
    first, second = link(tasks, entries)
    assert (first[1].failure, first[1].indices) == ("direct_post", (3,))
    assert (second[1].failure, second[1].indices) == ("redirect_get", (4, 0))
    # Even with enough records overall, another operation cannot fill a gap.
    entries[0] = (token(12), token(1), FAILED_VIEW)
    with pytest.raises(ValueError):
        link(tasks, entries)


@pytest.mark.parametrize(
    "hops",
    [
        (),
        (REDIRECT,),
        (FAILED_VIEW,),
        (DIRECT, FAILED_VIEW),
        (REDIRECT, VIEW),
        (DIRECT, REDIRECT),
        (REDIRECT, REDIRECT),
        (REDIRECT, FAILED_VIEW, DIRECT),
        (Hop("POST", "/cart", 500.0),),
        (Hop("POST", "/private", 500),),
    ],
)
def test_ambiguous_or_missing_add_hops(hops):
    rows = [(token(11), token(1), PRODUCT)]
    rows.extend((token(12), token(i), hop) for i, hop in enumerate(hops, 2))
    with pytest.raises(ValueError) as exc:
        link([task(1, PRODUCT, DIRECT)], rows)
    assert "private" not in str(exc.value)


@pytest.mark.parametrize(
    "entry",
    [
        None,
        (),
        [token(21), token(2), VIEW],
        ([], token(2), VIEW),
        ("private", token(2), VIEW),
        (token(20), token(2), VIEW),
        (token(21), token(1), VIEW),
        (token(21), token(0), VIEW),
        (token(21), token(10), VIEW),
        (token(21), token(11), VIEW),
        (token(21), "private", VIEW),
        (token(21), [], VIEW),
        (token(21), token(2), {}),
    ],
)
def test_invalid_or_reused_identifiers_abort_whole_batch(entry):
    with pytest.raises(ValueError) as exc:
        link([task(1, VIEW), task(2, VIEW)], [(token(11), token(1), VIEW), entry])
    assert "private" not in str(exc.value)
    assert token(1) not in str(exc.value)


@pytest.mark.parametrize("field", ["trace_id", "parent_span_id"])
def test_reused_manifest_identifiers_are_not_a_join_key(field):
    tasks = [task(1, VIEW), task(2, VIEW)]
    tasks[1][0][field] = tasks[0][0][field]
    entries = [(row["parent_span_id"], token(i), VIEW) for i, (row,) in enumerate(tasks, 1)]
    with pytest.raises(ValueError):
        link(tasks, entries)
