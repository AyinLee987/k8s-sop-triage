"""In-memory synthetic FastHttpUser manifests and projected frontend spans."""

import json
from copy import deepcopy
from dataclasses import asdict
from hashlib import sha256
from itertools import permutations

import pytest

from triage.http_links import Hop, link

MS = 1_000_000
START = 1_700_000_000_000_000_000
PRIVATE = "synthetic-private-identifier"


def token(value):
    return sha256(str(value).encode()).hexdigest()


def task(number=1, *, layout="checkout", failure=None):
    """Use the same clock slots for all tasks so proximity cannot disambiguate."""
    rows, spans = [], []

    def request(method, route, code, *, redirect=False):
        i = len(rows)
        identity = {
            "trace_id": token(("trace", number)),
            "parent_span_id": token(("parent", number, i)),
        }
        rows.append(
            dict(
                identity,
                method=method,
                route=route,
                status=code,
                error=code == 500,
                ms=4.25,
            )
        )
        chain = [("POST", 302), ("GET", code)] if redirect else [(method, code)]
        for j, (verb, status) in enumerate(chain):
            spans.append(
                {
                    **identity,
                    "span_id": token(("span", number, i, j)),
                    "service": "frontend",
                    "kind": "server",
                    "method": verb,
                    "route": route,
                    "code": status,
                    "status": "error" if status == 500 else "unset",
                    "start_ns": START + (10 * i + 2 * j) * MS,
                    "duration_ns": MS,
                }
            )

    if layout == "view":
        request("GET", "/cart", 500 if failure == "direct_get" else 200)
    else:
        request("GET", "/product", 500 if failure == "product" else 200)
        request(
            "POST",
            "/cart",
            500 if failure in ("direct_post", "redirect_get") else 200,
            redirect=failure != "direct_post",
        )
        if layout == "checkout":
            request("POST", "/cart/checkout", 500 if failure == "checkout" else 200)
    return rows, spans


@pytest.mark.parametrize(
    ("layout", "failure", "expected"),
    [
        ("view", None, [None]),
        ("view", "direct_get", ["direct_get"]),
        ("add", None, [None, None]),
        ("add", "direct_post", [None, "direct_post"]),
        ("checkout", None, [None, None, None]),
        ("checkout", "product", ["product", None, None]),
        ("checkout", "direct_post", [None, "direct_post", None]),
        ("checkout", "redirect_get", [None, "redirect_get", None]),
        ("checkout", "checkout", [None, None, "checkout"]),
    ],
)
def test_all_task_layouts_and_failure_attribution(layout, failure, expected):
    rows, spans = task(layout=layout, failure=failure)
    for ordering in permutations(spans):
        exported = list(ordering)
        saved = deepcopy((rows, exported))
        (requests,) = link([rows], exported)
        assert (rows, exported) == saved
        assert [request.failure for request in requests] == expected
        for client, request in zip(rows, requests, strict=True):
            assert request.client == Hop(
                client["method"], client["route"], client["status"]
            )
            originals = [
                s for s in spans if s["parent_span_id"] == client["parent_span_id"]
            ]
            assert [exported[i] for i in request.indices] == originals
            assert request.server == tuple(
                Hop(s["method"], s["route"], s["code"]) for s in originals
            )


def test_concurrent_tasks_share_times_but_never_parents_or_private_output():
    left, direct = task(1, failure="direct_post")
    right, redirect = task(2, failure="redirect_get")
    # A single Locust POST encompasses both redirect siblings.
    assert (
        redirect[1]["parent_span_id"]
        == redirect[2]["parent_span_id"]
        == right[1]["parent_span_id"]
    )
    exported = [
        redirect[2],
        direct[1],
        redirect[0],
        direct[2],
        redirect[3],
        direct[0],
        redirect[1],
    ]
    a, b = link([right, left], exported)
    assert a[1].failure == "redirect_get" and a[1].indices == (6, 0)
    assert b[1].failure == "direct_post" and b[1].indices == (1,)
    report = repr((a, b)) + json.dumps([asdict(r) for group in (a, b) for r in group])
    for span in exported:
        for key in ("trace_id", "parent_span_id", "span_id", "start_ns", "duration_ns"):
            assert key not in report and str(span[key]) not in report


def test_batch_bounds_without_relying_on_duplicate_identifiers():
    tasks, exported = [], []
    for i in range(512):
        rows, spans = task(i)
        tasks.append(rows)
        exported.extend(spans)
    result = link(tasks, exported[::-1])
    assert len(result) == 512 and all(len(group) == 3 for group in result)
    extra, spans = task(512)
    with pytest.raises(ValueError):
        link([*tasks, extra], [*exported, *spans])
    with pytest.raises(ValueError):
        link([], [])
    with pytest.raises(ValueError):
        link(tasks, exported * 2 + [spans[0]])


@pytest.mark.parametrize("bad", [None, {}, True, 0, "", (), []])
def test_invalid_json_shapes_and_empty_collections(bad):
    rows, spans = task()
    for tasks, exported in (
        (bad, spans),
        ([bad], spans),
        ([[bad]], spans),
        ([rows], bad),
        ([rows], [bad]),
    ):
        with pytest.raises(ValueError):
            link(tasks, exported)


@pytest.mark.parametrize("side", ["client", "server"])
def test_closed_schema_unknown_fields_and_private_values_are_never_echoed(side):
    rows, spans = task()
    row = (rows if side == "client" else spans)[1]
    for key in list(row):
        original = row.pop(key)
        with pytest.raises(ValueError):
            link([rows], spans)
        row[key] = original
    for key in ("session", "cookie", "email", "http.req.id", "url", "headers", PRIVATE):
        row[key] = PRIVATE
        with pytest.raises(ValueError) as exc:
            link([rows], spans)
        assert PRIVATE not in str(exc.value) and row["trace_id"] not in str(exc.value)
        del row[key]


@pytest.mark.parametrize(
    "bad",
    [
        None,
        True,
        False,
        [],
        {},
        1,
        1.0,
        "0" * 64,
        "f" * 63,
        "a" * 65,
        "A" * 64,
        "g" * 64,
        "a" * 64 + "\n",
        PRIVATE,
    ],
)
def test_invalid_digests_and_non_string_json_values(bad):
    for side, key in (
        ("client", "trace_id"),
        ("client", "parent_span_id"),
        ("server", "trace_id"),
        ("server", "parent_span_id"),
        ("server", "span_id"),
    ):
        rows, spans = task(layout="view")
        (rows if side == "client" else spans)[0][key] = bad
        with pytest.raises(ValueError) as exc:
            link([rows], spans)
        assert PRIVATE not in str(exc.value)


@pytest.mark.parametrize("bad", ["0" * 64, "b" * 63, "A" * 64, "c" * 64 + "\n"])
def test_matching_digests_still_need_valid_encoding(bad):
    for key in ("trace_id", "parent_span_id"):
        rows, spans = task(layout="view")
        rows[0][key] = spans[0][key] = bad
        with pytest.raises(ValueError):
            link([rows], spans)


def test_valid_identifiers_cannot_collapse_to_one_role():
    rows, spans = task(layout="view")
    rows[0]["parent_span_id"] = spans[0]["parent_span_id"] = rows[0]["trace_id"]
    with pytest.raises(ValueError):
        link([rows], spans)


def test_a_500_requires_both_client_and_server_error_marks():
    rows, spans = task(layout="view", failure="direct_get")
    for wrong in (False, 1, None):
        with pytest.raises(ValueError):
            link([[dict(rows[0], error=wrong)]], spans)
    with pytest.raises(ValueError):
        link([rows], [dict(spans[0], status="unset")])


@pytest.mark.parametrize(
    ("key", "bad"),
    [
        ("status", True),
        ("status", 200.0),
        ("status", "200"),
        ("status", 302),
        ("method", []),
        ("method", "get"),
        ("route", "/product/" + PRIVATE),
        ("route", {}),
        ("error", 0),
        ("error", None),
        ("error", True),
        ("ms", True),
        ("ms", "2"),
        ("ms", -0.001),
        ("ms", 30_000),
        ("ms", float("nan")),
        ("ms", float("inf")),
    ],
)
def test_bad_client_fields(key, bad):
    rows, spans = task()
    rows[0][key] = bad
    with pytest.raises(ValueError) as exc:
        link([rows], spans)
    assert PRIVATE not in str(exc.value)


@pytest.mark.parametrize(
    ("key", "bad"),
    [
        ("service", "checkoutservice"),
        ("kind", "client"),
        ("kind", {}),
        ("method", "POST"),
        ("method", None),
        ("route", "/cart"),
        ("route", []),
        ("status", "error"),
        ("status", "ok"),
        ("status", 200),
        ("code", 200.0),
        ("code", "200"),
        ("code", True),
        ("code", 404),
        ("duration_ns", -1),
        ("duration_ns", 30_000 * MS),
        ("duration_ns", False),
        ("duration_ns", 1.5),
        ("duration_ns", float("nan")),
        ("duration_ns", None),
        ("start_ns", 0),
        ("start_ns", True),
        ("start_ns", 2**63 - MS),
        ("start_ns", "1"),
    ],
)
def test_bad_server_fields(key, bad):
    rows, spans = task()
    spans[0][key] = bad
    with pytest.raises(ValueError):
        link([rows], spans)


@pytest.mark.parametrize("duration", [0, 30_000 * MS - 1])
def test_closed_end_timestamp_and_independent_clocks(duration):
    rows, spans = task(layout="view")
    rows[0]["ms"] = 0 if duration == 0 else 29_999.999
    spans[0].update(duration_ns=duration, start_ns=2**63 - 1 - duration)
    assert link([rows], spans)[0][0].indices == (0,)


def test_all_servers_are_claimed_exactly_once():
    rows, spans = task(failure="redirect_get")
    for i, span in enumerate(spans):
        for extra in (
            span,
            dict(span, span_id=token("extra")),
            dict(span, trace_id=token("unknown"), span_id=token("other")),
        ):
            with pytest.raises(ValueError):
                link([rows], [*spans, extra])
        with pytest.raises(ValueError):
            link([rows], spans[:i] + spans[i + 1 :])
    with pytest.raises(ValueError):
        link([rows], spans + task(2, layout="view")[1])


def test_wrong_task_layout_and_parent_or_trace_edges():
    rows, spans = task()
    for bad in (rows[:1], rows[1:], rows[::-1], rows + [rows[0]]):
        with pytest.raises(ValueError):
            link([bad], spans)
    for key, value in (
        ("trace_id", token("unknown")),
        ("parent_span_id", spans[0]["parent_span_id"]),
        ("parent_span_id", spans[1]["span_id"]),
    ):
        # A redirect GET must not be treated as a child of the frontend POST.
        changed = deepcopy(spans)
        changed[2][key] = value
        with pytest.raises(ValueError):
            link([rows], changed)
    for key, value in (
        ("trace_id", token("split")),
        ("parent_span_id", rows[0]["parent_span_id"]),
    ):
        changed, exported = deepcopy((rows, spans))
        changed[-1][key] = exported[-1][key] = value
        with pytest.raises(ValueError):
            link([changed], exported)


@pytest.mark.parametrize(
    ("source", "target"),
    [
        ("trace_id", "trace_id"),
        ("parent_span_id", "parent_span_id"),
        ("trace_id", "parent_span_id"),
        ("parent_span_id", "trace_id"),
        ("span_id", "span_id"),
        ("trace_id", "span_id"),
        ("parent_span_id", "span_id"),
    ],
)
def test_no_cross_task_reuse_or_role_collision(source, target):
    left, a = task(1, layout="view")
    right, b = task(2, layout="view")
    b[0][target] = a[0][source]
    if target in right[0]:
        right[0][target] = a[0][source]
    with pytest.raises(ValueError):
        link([left, right], a + b)


@pytest.mark.parametrize("i", [1, 2, 3])
def test_serial_task_may_touch_but_not_overlap_even_by_one_ns(i):
    rows, spans = task()
    previous = spans[i - 1]
    spans[i]["start_ns"] = previous["start_ns"] + previous["duration_ns"]
    assert link([rows], spans[::-1])
    spans[i]["start_ns"] -= 1
    with pytest.raises(ValueError):
        link([rows], spans[::-1])
    spans[i]["start_ns"] = previous["start_ns"] - 2 * MS
    with pytest.raises(ValueError):
        link([rows], spans)


def test_redirect_codes_must_match_the_client_and_missing_redirect_is_not_a_success():
    rows, spans = task()
    for i, code in ((1, 200), (1, 500), (2, 500), (3, 500)):
        changed = deepcopy(spans)
        changed[i].update(code=code, status="error" if code == 500 else "unset")
        with pytest.raises(ValueError):
            link([rows], changed)
    spans[1]["code"] = 200
    with pytest.raises(ValueError):
        link([rows], spans[:2] + spans[3:])


def test_coherent_relabeling_of_two_failed_chains_requires_an_independent_oracle():
    left, a = task(1, failure="direct_post")
    right, b = task(2, failure="redirect_get")
    # Both trusted client manifests contain the same operation, status and
    # elapsed time. Swapping every span's trace AND parent for those operations
    # leaves a second, internally consistent projection with opposite answers.
    original = link([left, right], a + b)
    for span, parent in ((a[1], right[1]), (b[1], left[1]), (b[2], left[1])):
        span.update({k: parent[k] for k in ("trace_id", "parent_span_id")})
    relabeled = link([left, right], a + b)
    assert [group[1].failure for group in original] == ["direct_post", "redirect_get"]
    assert [group[1].failure for group in relabeled] == ["redirect_get", "direct_post"]
