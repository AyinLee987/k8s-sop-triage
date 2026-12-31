"""R405. Check hand-built windows and synthetic floating point quantiles."""

from random import Random

import pytest

from scripts import ticket_transfer as tt
from scripts.ticket_trace_check import check

pd = pytest.importorskip("pandas")
CUT = 1_000
T = CUT * 1_000_000


def span(end, op="GetStatus", duration=1_000, status=200, service="ts-a"):
    return [service, op, T + end - duration, duration, status]


def frame(rows):
    return pd.DataFrame(rows, columns=tt.COLUMNS)


def test_completion_boundaries_first_observation_alias_and_stable_ties():
    data = frame(
        [
            span(-600_000_001, "case3456"),
            span(60_000_000, "fault"),
            span(-600_000_000),
            span(0),
            span(59_999_999, "case1234", service="ts-b"),
            span(-1, "case1234", service="ts-b"),
            span(-1, "case1234"),
            span(-1, "case2222"),
            span(-1, "", service="ts-z"),
            span(-1, "unused", service=""),
            span(-1, None),
            span(-1, "unused", service=None),
        ]
    )
    p = [1, 1.0, 1.0, 1, 0]
    record = {
        "spans": [4, 2],
        "trace": [
            ["ts-a", "GetStatus", p, p, 1.0],
            ["ts-b", "op_1", p, p, 1.0],
            ["ts-a", "op_1", p, None, 0.0],
            ["ts-a", "op_2", p, None, 0.0],
        ],
    }
    check(data, CUT, record)
    record["trace"].reverse()
    with pytest.raises(ValueError, match="ranking"):
        check(data, CUT, record)


def test_status_uses_only_known_denominator_and_rounded_percentiles():
    data = frame(
        [
            span(-1, duration=d, status=c)
            for d, c in zip(
                (1000, 2000, 3000, 4000, 5000, 6000),
                (None, 0, 200, "399", 400, "bad"),
                strict=True,
            )
        ]
        + [span(0, duration=2000, status=s) for s in (0, 199, 500, float("nan"))]
    )
    left = [6, 3.5, 5.5, 4, 1]
    right = [4, 2.0, 2.0, 3, 2]
    record = {"spans": [6, 4], "trace": [["ts-a", "GetStatus", left, right, 4.53]]}
    check(data, CUT, record)
    record["trace"][0][3][-1] = 3
    with pytest.raises(ValueError, match="ranking"):
        check(data, CUT, record)


def test_unknown_status_disables_error_term_and_p90_floor():
    data = frame([span(-1, status=None, duration=0), span(0, status=500)])
    check(
        data,
        CUT,
        {
            "spans": [1, 1],
            "trace": [
                ["ts-a", "GetStatus", [1, 0.0, 0.0, 0, 0], [1, 1.0, 1.0, 1, 1], 1000.0]
            ],
        },
    )


def test_invalid_times_and_missing_spans():
    bad = []
    for col in (2, 3):
        for v in (None, float("inf"), float("-inf"), float("nan"), -1):
            r = span(0, duration=T if col == 2 else 1)
            r[col] = v
            bad.append(r)
    data = frame(bad)
    check(data, CUT, {"spans": [0, 0], "trace": []})
    with pytest.raises(ValueError, match="counts"):
        check(data, CUT, {"spans": [0, 1], "trace": []})


def test_cutoff_order_with_equal_rankings_and_interpolated_halves():
    rng = Random(202701405)
    rows = []
    expected = []
    for i in range(35):
        n = i + 2
        micros = [rng.randrange(1, 20_000) for _ in range(n)]
        values = pd.Series(micros) / 1000
        pct = [round(float(x), 2) for x in values.quantile([0.5, 0.9])]
        p = [n, *pct, n, 0]
        service = "ts-" + str(100 - i)
        expected.append([service, "GetStatus", p, p, 1.0])
        for v in micros:
            rows.extend(span(end, service=service, duration=v) for end in (-1, 0))
    check(frame(rows), CUT, {"spans": [len(rows) // 2] * 2, "trace": expected[:20]})
