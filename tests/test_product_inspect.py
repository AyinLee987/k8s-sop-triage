"""A real loopback GET, byte-exact simulated kubectl output, no cluster."""

import json

import pytest
from test_product_page import DEFAULT_PRODUCT, REQUEST, page
from test_product_probe import store  # noqa: F401
from test_product_review import DETAIL, LIST, OTHER_ID, PRIVATE, events

from triage.product_inspect import MAX_LOG_BYTES, inspect_once, normalize


def prefixed(rows, pod="frontend-example"):
    return b"".join(f"[pod/{pod}/server] {json.dumps(row)}\n".encode() for row in rows)


def snapshot(site, error=LIST):
    assert len(site.calls) == 1
    session = site.calls[0][2]
    rows = events(page(session, site.ids).encode(), error)
    for row in rows:
        row["session"] = session
    return rows


def run(site, read):
    result = inspect_once(site.url, sandbox=True, expected_cards=4, read_logs=read)
    assert len(site.calls) == 1
    for secret in (
        site.calls[0][2],
        DEFAULT_PRODUCT,
        REQUEST,
        OTHER_ID,
        "Sample item",
        PRIVATE,
        "frontend-example",
    ):
        assert secret not in json.dumps(result)
    return result


@pytest.mark.parametrize(
    ("error", "stage", "method"),
    [
        (LIST, "list_rpc", "frontend/RecommendationService/ListRecommendations"),
        (DETAIL, "detail_rpc", "frontend/ProductCatalogService/GetProduct"),
        ("missing context", "unrecognized", None),
        (None, "no_warning_observed", None),
    ],
)
def test_fresh_get_and_same_request_only(store, error, stage, method):  # noqa: F811
    store.ids = ()

    def read():
        rows = snapshot(store, error)
        other = {**rows[0], "http.req.id": OTHER_ID}
        return prefixed([other], "frontend-b") + prefixed(rows)

    r = run(store, read)
    assert r["probe"]["status"] == "violation" and r["probe"]["visible_cards"] == 0
    assert r["snapshot"] == "read" and r["stage"] == stage and r["method"] == method
    assert r["warning_line"] == (4 if error else None)


@pytest.mark.parametrize(
    "case",
    [
        "partial",
        "no_prefix",
        "duplicates",
        "container",
        "namespace",
        "pod",
        "bad_json",
        "unreadable",
        "other",
        "split",
        "missing_end",
    ],
)
def test_no_assignment_on_damaged_snapshots(store, case):  # noqa: F811
    store.ids = ()

    def read():
        rows = snapshot(store)
        raw = prefixed(rows)
        if case == "partial":
            return raw[:-1]
        if case == "no_prefix":
            return raw.split(b"] ", 1)[1]
        if case == "duplicates":
            return raw.replace(b"{", b'{"message":"private",', 1)
        if case == "container":
            return raw.replace(b"/server]", b"/proxy]", 1)
        if case in ("pod", "namespace"):
            rows[1][case] = "other"
            return prefixed(rows)
        if case == "bad_json":
            return raw + b"[pod/frontend-a/server] not json\n"
        if case == "unreadable":
            raise OSError(PRIVATE)
        if case == "other":
            return raw.replace(REQUEST.encode(), OTHER_ID.encode())
        if case == "split":
            return prefixed(rows[:2]) + prefixed(rows[2:], "frontend-b")
        return prefixed(rows[:-1])

    result = run(store, read)
    assert result["stage"] == "unverified" and result["method"] is None
    assert result["probe"]["status"] == "violation"
    assert result["warning_line"] is result["rpc_code"] is None
    expected = (
        "read_failed"
        if case == "unreadable"
        else "read"
        if case in ("other", "split", "missing_end")
        else "invalid"
    )
    assert result["snapshot"] == expected


@pytest.mark.parametrize("kind", ["http", "html", "failure"])
def test_no_log_access_for_invalid_pages(store, kind):  # noqa: F811
    if kind == "html":
        store.transform = lambda _: b"<html>broken</html>"
    else:
        store.status = 503 if kind == "http" else None
    r = run(store, lambda: pytest.fail("unexpected access"))
    assert r["snapshot"] == "not_read" and r["stage"] == "unverified"
    assert r["probe"]["status"] in ("failed", "unknown")


def test_bound_snapshot_and_normalize_prefix_without_losing_citation():
    for bad in (b"", b"x" * MAX_LOG_BYTES + b"\n", b"[pod/a/server] []\n", b'[pod/a/server] {"n":1e999}\n'):
        with pytest.raises(ValueError):
            normalize(bad)
    assert normalize(b"[pod/a/server] {}\r\n") == b'{"pod":"a"}\n'


def test_only_exact_homepage_notice_after_verified_prefix_is_skipped():
    msg = b"env platform is either empty or invalid"
    prefix = b"[pod/frontend-a/server] "
    assert normalize(prefix + msg + b"\n" + prefix + b"{}\n") == b'\n{"pod":"frontend-a"}\n'
    for line in (msg, prefix + msg + b" ", prefix + msg + b"{}", b"[pod/a/proxy] " + msg):
        with pytest.raises(ValueError):
            normalize(line + b"\n")

@pytest.mark.parametrize("name, valid", [("frontend-example", True), ("frontend-b", False), (None, False)])
def test_log_hostname_disagrees_with_the_kubectl_prefix(store, name, valid):  # noqa: F811
    store.ids = ()

    def read():
        rows = snapshot(store, DETAIL)
        rows[2]["hostname"] = name
        return prefixed(rows)

    result = run(store, read)
    assert result["probe"]["status"] == "violation"
    if valid:
        assert result["stage"] == "detail_rpc" and result["snapshot"] == "read"
    else:
        assert result["stage"] == "unverified" and result["snapshot"] == "invalid"
        assert result["method"] is result["warning_line"] is result["rpc_code"] is None
