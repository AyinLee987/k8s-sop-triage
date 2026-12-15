"""Synthetic response headers and frontend records. No tracing inputs."""

import json
from copy import deepcopy
from dataclasses import asdict
from itertools import permutations

import pytest

from triage.http_links import Hop, Request
from triage.http_receipts import digest, link

UUID = "12345678-90ab-4cde-8fab-0123456789ab"
PRODUCT = Hop("GET", "/product", 200)
POST_ERROR = Hop("POST", "/cart", 500)
REDIRECT = Hop("POST", "/cart", 302)
VIEW = Hop("GET", "/cart", 200)
VIEW_ERROR = Hop("GET", "/cart", 500)
ORDER = Hop("POST", "/cart/checkout", 200)


def key(n):
    return digest(f"12345678-90ab-4cde-8fab-{n:012x}")


def checkout(*, direct=False, offset=0):
    clients = [[PRODUCT, POST_ERROR, ORDER]]
    receipts = [[[key(offset)], [key(offset + 1)], [key(offset + 3)]]]
    frontend = [
        (key(offset), PRODUCT),
        (key(offset + 1), POST_ERROR if direct else REDIRECT),
    ]
    if not direct:
        receipts[0][1].append(key(offset + 2))
        frontend.append((key(offset + 2), VIEW_ERROR))
    frontend.append((key(offset + 3), ORDER))
    return clients, receipts, frontend


def test_digest_domain_and_variant_bits():
    assert (
        digest(UUID)
        == "8bac9fd8c5372541567ca946ddbba43ef6c52309c63e9e1f05ecf5ca695d32ac"
    )
    for variant in "89ab":
        assert len(digest(UUID.replace("8fab", variant + "fab"))) == 64


@pytest.mark.parametrize(
    "invalid",
    [
        None,
        True,
        1,
        [],
        {},
        UUID.encode(),
        UUID.upper(),
        UUID + "\n",
        " " + UUID,
        UUID.replace("-", ""),
        UUID.replace("4cde", "7cde"),
        UUID.replace("8fab", "cfab"),
        UUID.replace("8fab", "7fab"),
        UUID.replace("a", "g"),
        UUID[:-1],
        "00000000-0000-0000-0000-000000000000",
    ],
)
def test_digest_requires_canonical_uuid4(invalid):
    with pytest.raises(ValueError) as exc:
        digest(invalid)
    assert "12345678" not in str(exc.value)


@pytest.mark.parametrize("direct", [True, False])
def test_client_sequence_defines_hop_order_for_every_export_permutation(direct):
    tasks, receipts, frontend = checkout(direct=direct)
    for ordering in permutations(frontend):
        exported = list(ordering)
        saved = deepcopy((tasks, receipts, exported))
        (group,) = link(tasks, receipts, exported)
        assert (tasks, receipts, exported) == saved
        indices = [
            tuple(exported.index(entry) for entry in entries)
            for entries in (frontend[:1], frontend[1:-1], frontend[-1:])
        ]
        assert group == (
            Request(PRODUCT, (PRODUCT,), indices[0]),
            Request(
                POST_ERROR,
                (POST_ERROR,) if direct else (REDIRECT, VIEW_ERROR),
                indices[1],
            ),
            Request(ORDER, (ORDER,), indices[2]),
        )
        assert group[1].failure == ("direct_post" if direct else "redirect_get")
        report = repr(group) + json.dumps([asdict(r) for r in group])
        assert all(identifier not in report for identifier, _ in exported)


def test_view_add_and_checkout_tasks_can_interleave():
    failed_product = Hop("GET", "/product", 500)
    failed_order = Hop("POST", "/cart/checkout", 500)
    tasks, receipts, frontend = checkout()
    tasks[0][-1] = failed_order
    frontend[-1] = (key(3), failed_order)
    tasks.extend([[VIEW_ERROR], [failed_product, Hop("POST", "/cart", 200)]])
    receipts.extend([[[key(4)]], [[key(5)], [key(6), key(7)]]])
    frontend.extend(
        [
            (key(4), VIEW_ERROR),
            (key(5), failed_product),
            (key(6), REDIRECT),
            (key(7), VIEW),
        ]
    )
    a, b, c = link(tasks, receipts, frontend[::2] + frontend[1::2])
    assert a[-1].failure == "checkout" and a[1].indices == (4, 1)
    assert b[0].failure == "direct_get" and b[0].indices == (2,)
    assert c[0].failure == "product" and c[1].failure is None
    assert c[1].server == (REDIRECT, VIEW) and c[1].indices == (3, 7)


def test_task_boundaries_have_distinct_identifiers():
    tasks, receipts, frontend = [], [], []
    with pytest.raises(ValueError):
        link(tasks, receipts, frontend)
    for i in range(513):
        t, r, f = checkout(offset=4 * i)
        tasks.extend(t)
        receipts.extend(r)
        frontend.extend(f)
    assert len(link(tasks[:-1], receipts[:-1], frontend[:-4][::-1])) == 512
    with pytest.raises(ValueError):
        link(tasks, receipts, frontend)


@pytest.mark.parametrize("invalid", [None, {}, [], (), "x", False, 0, 1.0])
def test_malformed_batches_and_nested_shapes(invalid):
    tasks, receipts, frontend = checkout()
    for bad in [
        (invalid, receipts, frontend),
        (tasks, invalid, frontend),
        (tasks, receipts, invalid),
        ([invalid], receipts, frontend),
        (tasks, [invalid], frontend),
        (tasks, [[invalid, *receipts[0][1:]]], frontend),
        ([[invalid, *tasks[0][1:]]], receipts, frontend),
        (tasks, receipts, [invalid, *frontend[1:]]),
        (tasks, receipts, [(key(0), invalid), *frontend[1:]]),
    ]:
        with pytest.raises(ValueError):
            link(*bad)


@pytest.mark.parametrize(
    "bad",
    [
        None,
        True,
        0,
        1.0,
        {},
        [],
        UUID,
        "f" * 63,
        "0" * 64,
        "F" * 64,
        "g" * 64,
        "a" * 65,
        "a" * 64 + "\n",
    ],
)
def test_identical_invalid_tokens_on_both_sides_cannot_match(bad):
    with pytest.raises(ValueError) as exc:
        link([[VIEW]], [[[bad]]], [(bad, VIEW)])
    assert UUID not in str(exc.value)


def test_closed_records_and_errors_do_not_echo_identifiers():
    extra = Hop("GET", "/cart", 200)
    vars(extra)["private"] = UUID
    for entry in (
        [key(0), VIEW],
        (key(0), VIEW, UUID),
        (key(0), extra),
        (key(0), asdict(extra)),
    ):
        with pytest.raises(ValueError) as exc:
            link([[VIEW]], [[[key(0)]]], [entry])
        assert UUID not in str(exc.value) and key(0) not in str(exc.value)
    with pytest.raises(ValueError) as exc:
        link([[Hop("GET", "/product/" + UUID, 200)]], [[[key(0)]]], [(key(0), VIEW)])
    assert UUID not in str(exc.value) and key(0) not in str(exc.value)


@pytest.mark.parametrize(
    "bad",
    [
        Hop("GET", "/cart", 200.0),
        Hop("GET", "/cart", True),
        Hop("GET", "/cart", "200"),
        Hop([], "/cart", 200),
        Hop("GET", {}, 200),
        Hop("get", "/cart", 200),
        Hop("GET", "/cart", 302),
        Hop("GET", "/cart", 404),
        Hop("GET", "/cart/", 500),
        PRODUCT,
        ORDER,
        POST_ERROR,
    ],
)
def test_matching_but_invalid_client_or_task(bad):
    with pytest.raises(ValueError):
        link([[bad]], [[[key(0)]]], [(key(0), bad)])


@pytest.mark.parametrize("position", range(4))
def test_missing_frontend_hop_and_unmatched_response(position):
    tasks, receipts, frontend = checkout()
    with pytest.raises(ValueError):
        link(tasks, receipts, frontend[:position] + frontend[position + 1 :])
    frontend[position] = (key(100), frontend[position][1])
    with pytest.raises(ValueError) as exc:
        link(tasks, receipts, frontend)
    assert key(100) not in str(exc.value) and key(position) not in str(exc.value)


def test_duplicate_or_unclaimed_headers_and_frontend_rows():
    tasks, receipts = [[VIEW], [VIEW]], [[[key(0)]], [[key(1)]]]
    frontend = [(key(0), VIEW), (key(1), VIEW)]
    for rows in (
        frontend + [frontend[0]],
        [frontend[0]] * 2,
        frontend + [(key(2), VIEW)],
    ):
        with pytest.raises(ValueError):
            link(tasks, receipts, rows)
    with pytest.raises(ValueError):
        link(tasks, receipts[:1] * 2, frontend)
    with pytest.raises(ValueError):
        link(tasks, receipts[:1], frontend)
    with pytest.raises(ValueError):
        link(tasks, receipts + [receipts[0]], frontend)


def test_redirect_headers_must_be_ordered_and_bound_to_the_right_operation():
    tasks, receipts, frontend = checkout()
    product, cart, order = receipts[0]
    for bad in (
        [product, cart[::-1], order],
        [product, cart[:1], order],
        [product, cart[1:], order],
        [product, cart + cart[:1], order],
        [product, cart[:1] * 2, order],
        [product + cart[:1], cart[1:], order],
        [order, cart, product],
        [product, cart],
        [product, cart, order, order],
    ):
        with pytest.raises(ValueError):
            link(tasks, [bad], frontend)
    with pytest.raises(ValueError):
        link([tasks[0][::-1]], [receipts[0][::-1]], frontend)


@pytest.mark.parametrize(
    ("position", "wrong"),
    [
        (0, Hop("GET", "/product", 200.0)),
        (1, POST_ERROR),
        (1, Hop("POST", "/cart", 303)),
        (2, VIEW),
        (2, POST_ERROR),
        (3, Hop("POST", "/cart/checkout", 500)),
    ],
)
def test_wrong_hop_code_route_or_method(position, wrong):
    tasks, receipts, frontend = checkout()
    frontend[position] = (key(position), wrong)
    with pytest.raises(ValueError):
        link(tasks, receipts, frontend)


def test_successful_add_is_never_a_single_response():
    tasks, receipts, frontend = checkout(direct=True)
    tasks[0][1] = Hop("POST", "/cart", 200)
    frontend[1] = (key(1), tasks[0][1])
    with pytest.raises(ValueError):
        link(tasks, receipts, frontend)


def test_swapped_receipts_for_equal_client_outcomes_need_independent_ground_truth():
    a, left, direct = checkout(direct=True)
    b, right, redirect = checkout(offset=4)
    tasks, receipts, frontend = a + b, left + right, direct + redirect
    before = link(tasks, receipts, frontend)
    receipts[0][1], receipts[1][1] = receipts[1][1], receipts[0][1]
    after = link(tasks, receipts, frontend)
    assert [g[1].failure for g in before] == ["direct_post", "redirect_get"]
    assert [g[1].failure for g in after] == ["redirect_get", "direct_post"]
