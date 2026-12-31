"""R405. Distinguish unknown status, delayed completions and unavailable choices."""

import pytest

from scripts import ticket_trace as r

NAMES = ["ts-a", "ts-b"]
CUT = 10000
OP = "find ts.routes"


def example(points):
    pd = pytest.importorskip("pandas")
    return pd.DataFrame(
        [
            {
                "startTime": CUT * r.US + end - duration,
                "duration": duration,
                "statusCode": code,
                "serviceName": src,
                "operationName": op,
            }
            for end, duration, code, src, op in points
        ]
    )


def test_right_limit_and_visible_operation_numbers():
    data = example(
        [
            (-600 * r.US - 1, 1000, 0, "ts-a", "private key"),
            (-600 * r.US, 1000, 0, "ts-a", "abc+def"),
            (-1, 1000, 0, "ts-a", "abc+def"),
            (0, 2000, None, "ts-a", "abc+def"),
            (60 * r.US - 1, 2000, 503, "ts-a", "abc+def"),
            (60 * r.US, 1000000, 500, "ts-a", "abc+def"),
        ]
    )
    x = r.extract(data, CUT, NAMES)
    assert x["spans"] == [2, 2] and x["status"] == 3 and x["masked"] == 1
    assert x["trace"] == [
        ["ts-a", "op_0", [2, 1.0, 1.0, 2, 0], [2, 2.0, 2.0, 1, 1], 12.0]
    ]
    assert x["reasons"] == ["spans", "support"]
    assert x["emitter"] == "ts-a"


def test_no_known_status_either_side():
    a = [(-1, 1000, None, "ts-a", OP)] * 30
    b = [(1000, 4000, 501, "ts-a", OP)] * 30
    x = r.extract(example(a + b), CUT, NAMES)
    assert x["eligible"] and x["trace"][0][-1] == 4.0
    assert x["masked"] == 0 and x["status"] == 30
    assert not r.extract(example(a + b[:29]), CUT, NAMES)["eligible"]


def test_bad_duration_and_missing_operation():
    data = example([(0, -1, 0, "ts-a", OP), (0, 1, 0, "ts-b", None)])
    x = r.extract(data, CUT, NAMES)
    assert x["discarded"] == 2 and not x["eligible"] and x["emitter"] is None


def test_emitter_must_be_visible_and_unique():
    def row(src):
        return [src, OP, None, None, 0.0]

    assert r.emitter([row("ts-a"), row("ts-b")], NAMES) is None
    assert r.emitter([row("ts-c")], NAMES) is None
    assert r.emitter([row("ts-b")] * 20, NAMES) is None
    assert r.emitter([row("ts-a")] * 2, NAMES) == "ts-a"


def test_independent_rebuild_uses_identical_cut_and_group_order():
    from random import Random

    from scripts import ticket_trace_check as other

    rng = Random(405)
    raw = []
    for i in range(4000):
        raw.append(
            (
                rng.randrange(-700 * r.US, 100 * r.US),
                rng.randrange(200000),
                rng.choice([None, 0, 200, 400, 503]),
                rng.choice(NAMES),
                rng.choice([OP, "Get", "case-1234", "", " ", None]),
            )
        )
    data = example(raw)
    record = r.extract(data, CUT, NAMES)
    assert record["eligible"] and record["masked"] > 0
    other.check(data, CUT, record)
    record["spans"][0] += 1
    with pytest.raises(ValueError):
        other.check(data, CUT, record)


def test_recheck_mistakes_after_observable_coverage():
    items = {k: {"eligible": True} for k in "abcdef"}
    marks = {"all": {"selectable_wrong": list("abcde")}}
    labels = {k: {"service": "x"} for k in items}
    assert not r.ready(items, marks, labels)["advance"]
    labels["a"]["service"] = "other"
    result = r.ready(items, marks, labels)
    assert result["advance"] and result["eligible"] == list("abcdef")
    items["d"]["eligible"] = False
    assert not r.ready(items, marks, labels)["advance"]
