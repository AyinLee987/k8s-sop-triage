import json
import time

import pytest

from scripts import route_notice_trial as check
from scripts.route_gate_review import measure
from triage import route_snapshot

NOTICE = "env platform is either empty or invalid"


def done(i=1, method="GET", path="/", status=200, ms=180):
    return json.dumps(
        {
            "message": "request complete",
            "http.req.id": f"test-{i}",
            "http.req.path": path,
            "http.req.method": method,
            "http.resp.status": status,
            "http.resp.took_ms": ms,
            "session": "visitor",
            "timestamp": "2026-01-01T00:01:05Z",
        }
    )


def read(body):
    return measure(body, int(time.time()) - 3)


@pytest.mark.parametrize("end", ["\n", "\r\n"])
def test_only_the_complete_notice_preserves_route_counts(end):
    clean = end.join(
        [
            done(),
            done(),
            done(2, "GET", "/product/ABC123XYZ9", 503),
            done(3, "GET", "/product/abc123xyz9", 302),
            done(4, "POST", "/cart/checkout", 200, 4),
        ]
    )
    decorated = NOTICE + end + clean + end + NOTICE + end
    stats, rows, body = read(decorated)
    assert stats["duplicate_requests"] == 1
    actual = route_snapshot.capture(stats, rows, body)
    assert actual == route_snapshot.capture(*read(clean))
    assert actual["routes"] == check.independent(rows)
    assert actual["routes"]["GET /product/*"]["ge180_5xx"] == 1


@pytest.mark.parametrize(
    "bad",
    [
        NOTICE,
        NOTICE + "\r",
        " " + NOTICE + "\n",
        NOTICE + " \n",
        NOTICE.upper() + "\n",
        NOTICE[:-1] + "\n",
        NOTICE + "\r\r\n",
        NOTICE + "\x00\n",
        NOTICE + "{}\n",
        json.dumps(NOTICE) + "\n",
        '{"x":"' + NOTICE + '"',
        NOTICE + "\nother\n",
        NOTICE + '\n{"message":"partial"',
        NOTICE + '\n{"x":1,"x":2}',
    ],
)
def test_unknown_input_keeps_abstention(bad):
    stats, rows, clean = read(done())
    assert route_snapshot.capture(stats, rows, clean + "\n" + bad) is None


def test_size_and_count_checks_before_ignoring_lines(monkeypatch):
    stats, rows, clean = read(done())
    line = NOTICE + "\n"
    assert route_snapshot.capture(stats, rows, line * 100_000 + clean) is None
    monkeypatch.setattr(route_snapshot, "MAX_BYTES", len(clean))
    assert route_snapshot.capture(stats, rows, line + clean) is None


def test_passing_every_non_object_can_hide_a_broken_page():
    clean = done()
    stats, rows, _ = read(clean)
    damaged = clean + "\n" + NOTICE + '\n{"message":"partial"'
    assert route_snapshot.capture(stats, rows, damaged) is None
    # Negative control: retaining only valid objects hides the corruption.
    retained = []
    for line in damaged.splitlines():
        try:
            check.parse_object(line)
        except ValueError:
            continue
        retained.append(line)
    assert route_snapshot.capture(stats, rows, "\n".join(retained)) is not None


def test_comparison_requires_agreement_across_all_fields():
    def strict(stats, rows, body):
        return None if NOTICE in body else route_snapshot.capture(stats, rows, body)

    text = done() + "\n" + NOTICE + "\n" + done(2, status=502)
    report = check.inspect(text, int(time.time()) - 3, strict)
    assert report["notices"] == 1 and not report["old"] and report["new"]
    assert report["agreement"] and report["errors"] == report["slow_not_5xx"] == 1
    with pytest.raises(ValueError, match="reference"):
        check.inspect(text, int(time.time()) - 3, lambda *_: None)
