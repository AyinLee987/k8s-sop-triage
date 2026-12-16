"""HTTP clocks are compared within one page, retaining arrival order and positive endpoints."""

import json

import pytest
from test_currency_draft import bound
from test_currency_timing import FRONT, HOME_ID, ORDER_ID, PRIVATE, http, stamp

from scripts import frontend_clock as cli
from triage import frontend_clock as fc


def lines(o=(100, 300), h=(400, 600)):
    return [
        http(o[0], "request started", False),
        http(o[1], "request complete", False, o[1] - o[0]),
        http(h[0], "request started", True),
        http(h[1], "request complete", True, h[1] - h[0]),
    ]


def check(rows, *, end=1500, partial=False):
    event = {"service": FRONT, "call": 5, "visible_from": 4}
    args = {
        "pod_name": "frontend-private",
        "namespace": "boutique",
        "start_time": stamp(0),
        "end_time": stamp(end),
    }
    body = "\n".join(row if type(row) is str else json.dumps(row) for row in rows)
    return fc.measure(event, args, (len(rows), len(rows), len(rows), 0), body, "", partial=partial)


@pytest.mark.parametrize(
    "home,kind,ms",
    [
        ((40, 90), "home_first", 10),
        ((300, 410), "touching", 0),
        ((200, 400), "overlap", 100),
        ((50, 400), "overlap", 200),
        ((150, 200), "overlap", 50),
        ((350, 500), "order_first", 50),
    ],
)
def test_compare_boundaries_and_keep_original_lines(home, kind, ms):
    data = check(lines(h=home))
    assert data["intervals"] == 2
    assert data["pairs"] == [{"order": [1, 2], "home": [3, 4], "relation": kind, "distance_ns": ms * 1_000_000}]
    assert data["reversed_requests"] == 0


def test_interleaved_log_does_not_require_sorting():
    a, b, c, d = lines()
    data = check([a, c, "env platform is either empty or invalid", b, d])
    assert data["backsteps"] == 1 and data["max_backstep_ns"] == 100_000_000
    assert data["reversed_requests"] == 0 and data["intervals"] == 2
    assert data["pairs"][0]["order"] == [1, 4]
    assert data["pairs"][0]["home"] == [2, 5]
    bad = check([b, c, a, d])
    assert bad["reversed_requests"] == 1 and bad["intervals"] == 1
    assert not bad["pairs"]


@pytest.mark.parametrize(
    "change",
    [
        {"http.resp.status": True},
        {"http.resp.took_ms": 199},
        {"http.resp.took_ms": 200.0},
        {"session": "different"},
        {"http.req.method": "GET"},
        {"http.req.path": "/"},
        {"severity": "info"},
        {"http.req.id": "different"},
        {"message": "unrecognized"},
    ],
)
def test_no_splicing_on_corruption(change):
    data = lines()
    data[1].update(change)
    r = check(data)
    assert not r["pairs"] and r["intervals"] == 1


@pytest.mark.parametrize("idx", [0, 1])
def test_duplicate_boundary_vetoes_matching_interval(idx):
    data = lines()
    data.insert(idx, data[idx])
    assert check(data)["intervals"] == 1


@pytest.mark.parametrize(
    "change",
    [
        {"container": "sidecar"},
        {"pod": "wrong"},
        {"namespace": "other"},
        {"hostname": ""},
        {"timestamp": None},
        {"time": 1},
        {"level": "error"},
        {"http.req.id": ""},
        {"http.req.id": None},
        {"severity": "bogus"},
    ],
)
def test_ambiguous_page_is_not_used(change):
    rows = lines()
    rows[0].update(change)
    assert check(rows) is None


def test_check_all_edges_and_reject_malformed_json():
    a, b, c, d = lines()
    assert check([a, d, c, b], end=500) is None
    assert check([a, '{"message":"request started","message":"request complete"}', b]) is None


def test_verified_receipts_are_kept_as_separate_observations():
    raw = bound([(FRONT, lines((100, 325), (1107, 1325)))])
    result = fc.inspect(raw)
    assert result["verified"] == 2
    assert len(result["pages"]) == 2
    stats = cli.summarize({"sample": result})
    assert stats["all"]["intervals"] == 4 and stats["all"]["pairs"] == 2
    assert stats["with_pairs"] == 1
    output = cli.render({"summary": stats, "runs": {"sample": result}}) + json.dumps(result)
    assert "782.000" in output
    for secret in [PRIVATE, HOME_ID, ORDER_ID, "private", "2027-02-03", "/cart", "http.req.id"]:
        assert secret not in output


def extra(when=1550):
    event = http(when, "request started", True)
    return {**event, "http.req.id": "another-private-request"}


def test_scope_does_not_expand_to_recover_a_good_pair():
    data = lines() + [extra()]
    assert check(data) is None
    r = check(data, partial=True)
    assert r["intervals"] == 2
    assert r["partial"] == {
        "outside_lines": [5],
        "withheld_requests": 1,
        "withheld_lines": 1,
        "max_excess_ns": 50_000_000,
    }
    assert r["pairs"] == check(lines())["pairs"]
    assert "another-private" not in json.dumps(r)


@pytest.mark.parametrize("tag", ["request started", "request complete", "home"])
def test_exclude_all_lines_for_an_identity_with_one_outside_row(tag):
    data = lines() + [http(1600, tag, True)]
    r = check(data, partial=True)
    assert r["intervals"] == 1 and r["route_counts"] == {"order": 1} and not r["pairs"]
    assert r["partial"]["withheld_lines"] == 3
    assert r["partial"]["outside_lines"] == [5]


def test_excess_less_than_one_microsecond_is_not_rounded_away():
    extra_event = extra(1500)
    assert "partial" not in check(lines() + [extra_event], partial=True)
    extra_event["timestamp"] = stamp(1500, 1)
    r = check(lines() + [extra_event], partial=True)
    assert r["partial"]["max_excess_ns"] == 1
    assert check(lines() + [extra_event]) is None


def test_partial_excludes_identity_across_an_interleaved_page():
    outside = extra()
    data = [outside, lines()[0], extra(600), lines()[1], *lines()[2:]]
    r = check(data, partial=True)
    assert r["partial"]["withheld_lines"] == 2 and r["backsteps"] == 2
    assert r["pairs"][0]["order"] == [2, 4] and r["pairs"][0]["home"] == [5, 6]


def test_malformed_outside_rows_do_not_disappear():
    for change in ({"container": "other"}, {"message": "home", "http.req.id": None}, {"timestamp": None}):
        assert check(lines() + [{**extra(), **change}], partial=True) is None
    assert check(lines()[:1] + [extra()], partial=True) is None


def test_fully_supported_pages_identical():
    assert check(lines(), partial=True) == check(lines())
    assert fc.inspect(bound()) == fc.inspect(bound(), partial=True)
