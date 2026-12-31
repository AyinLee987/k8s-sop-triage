import json

import pytest

from scripts import request_coverage as c


def test_select_first_even_if_no_eligible_requests():
    body = "2026-01-01T00:00:00Z foo\n2026-01-01T00:00:02Z bar"
    first = c.ci.timestamp_ns("2026-01-01T00:00:01Z")

    def query(n, text, **extra):
        return (
            {"n": n, "op": "logs frontend-aaaaa-bbbbb"},
            None,
            {"args": {"command": "logs", **extra}, "data": text},
        )

    stream = [
        query(1, body, contains="x"),
        query(2, "bad\n" + body),
        query(3, body),
        query(4, body),
    ]
    assert c.select(stream[:2], first) is None
    assert c.select(stream, first) == 3
    with pytest.raises(ValueError):
        c.extract(body, body, {}, first, first + 1)


def test_shortening_rejects_partial_lines_at_either_boundary():
    _, kept = c.visible_lines("a" * 800 + "\n" + "b" * 2000 + "\n" + "c" * 800)
    assert kept == [{0}, {2}]
    assert c.visible_lines("a" * 801 + "\n" + "c" * 801)[1] == [set(), set()]
    assert c.visible_lines("a" * 1598 + "\nx")[1] == [{0, 1}]


def test_parse_does_not_use_old_one_second_threshold():
    a = "2026-01-01T00:00:00Z"
    b = "2026-01-01T00:00:00.180Z"
    key = "01234567-aaaa-bbbb-cccc-000000000000"
    obj = {
        "http.req.id": key,
        "http.req.path": "/cart",
        "http.req.method": "GET",
        "session": "u",
    }
    start = dict(obj, timestamp=a, message=c.ci.START)
    end = {
        **obj,
        "timestamp": b,
        "message": c.ci.END,
        "http.resp.status": 200,
        "http.resp.took_ms": 180,
    }
    body = a + " " + json.dumps(start) + "\n" + b + " " + json.dumps(end)
    left, right = map(c.ci.timestamp_ns, (a, b))

    def result(raw):
        book = {}
        return c.extract(raw, c.inp.clean(raw, book), book, left, right)[0][key]

    assert result(body) == c.Sample("cart_slow", left, right, True, True)
    assert c.bucket("cart", 179.99) == "cart_fast"
    assert not result(body.replace('"u"', '"password"')).clean
    large = body.replace('"u"', '"' + ("x " * 600) + 'z"')
    assert result(large).clean and not result(large).kept
    split = body.replace("\n", "\n" + a + " " + ("x " * 1000) + "\n")
    assert result(split).clean and not result(split).kept


@pytest.mark.parametrize(
    "a,b,kind",
    [
        (0, 5, "enter"),
        (5, 10, "whole"),
        (0, 11, "span"),
        (7, 11, "exit"),
        (11, 12, "outside"),
        (11, 10, "reversed"),
    ],
)
def test_inclusive_clock(a, b, kind):
    sample = c.Sample("checkout_fast", a, b, True, False)
    win = (5, 10)
    assert c.timing(sample, win) == kind
    row = c.cover({"key": sample}, win)[sample.bucket]
    assert row[kind] == 1 and row.get("completed", 0) == (5 <= b <= 10)
    assert "kept_completed" not in row


def test_literal_only_and_repeated_pages():
    assert c.matches("a-id id2 ID id_3 token=id\n'id'", {"id"}) == {"id": 2}
    name = "a-aaaaa-bbbbb"
    stream = [
        ({"n": i}, {"command": ["logs", name]}, {"data": body})
        for i, body in enumerate(["", "noise", "id id"], 1)
    ]
    sample = c.Sample("cart_fast", 10, 20, True, True)
    row = c.service_row("a", (name, {}, None), stream, {"id": sample}, 1, 2)
    assert row["bodies"] == [0, 1, 2]
    assert row["literal"] == {
        "any": {"cart_fast": 1},
        "returned_by_handoff": {},
        "repeated": 1,
        "occurrences": 2,
    }
    assert "literal" not in c.service_row("frontend", None, [], {}, 0, 0)


def test_original_window_has_submillisecond_resolution():
    text = (
        c.cpu.START
        + "\n第 1、3 行  2026-01-01T00:00:00.000000001Z 至 2026-01-01T00:00:00.000000002Z\n第 2 行  "
        + c.cpu.MISALIGNED
    )
    spans = c.endpoints(text)
    assert set(spans) == {1, 3} and spans[1][1] - spans[3][0] == 1


def test_sealed_handoff_identity_and_no_future_pages():
    cases = c.verified()
    assert len(cases) == 16
    for k, v in cases.items():
        assert set(v["services"]) == set(c.t.SERVICES)
        assert v["front"] <= v["shown"]
        if k in c.t.CASES:
            assert v["shown"] == v["cut"] == v["front"]
        else:
            assert v["shown"] == v["total"]
        for label in c.BINS:
            a, b, d = [
                v["pairs"][key].get(label, 0) for key in ("raw", "clean", "kept")
            ]
            assert 0 <= d <= b <= a
        for row in v["services"].values():
            assert sorted(row["bodies"]) == row["bodies"]
            if "coverage" in row:
                assert (
                    row["binding"] and row["hits"] > 0 and row["interval"] == "aligned"
                )
                for label, group in row["coverage"].items():
                    assert (
                        sum(
                            group.get(key, 0)
                            for key in (
                                "enter",
                                "whole",
                                "exit",
                                "span",
                                "outside",
                                "reversed",
                            )
                        )
                        == v["pairs"]["raw"][label]
                    )
