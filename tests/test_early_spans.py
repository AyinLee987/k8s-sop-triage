"""R402. Completed spans, missing status denominators and endpoint boundaries."""

import pytest

from scripts import early_spans as s

CUT = 10000


def sample(*rows):
    pd = pytest.importorskip("pandas")
    return pd.DataFrame(
        [
            {
                "serviceName": "frontendservice",
                "operationName": "/shop.CartService/Call",
                "startTime": CUT * s.US + start,
                "duration": duration,
                "statusCode": code,
            }
            for start, duration, code in rows
        ]
    )


def test_boundaries_and_unfinished_exclusion():
    df = sample(
        (-600 * s.US - 1000, 1000, 0),
        (-1000, 1000, 0),
        (59 * s.US, s.US, 500),
        (60 * s.US, 1, 0),
    )
    d = s.extract(df, CUT, ["frontend", "cartservice"])
    assert d["60"]["spans"] == [1, 1]
    assert [d["60"][k] for k in ["into_before", "into_after", "unfinished"]] == [
        1,
        1,
        1,
    ]
    assert d["180"]["spans"] == [1, 3]
    assert d["60"]["trace"]["end_known"]["best"] == 1
    assert d["60"]["trace"]["start_known"]["best"] == 1010
    assert d["60"]["trace"]["end_known"]["source"] == "frontend"
    df.loc[2, "duration"] = 62 * s.US
    assert (
        d["60"]["trace"]["end_known"]
        == s.extract(df, CUT, ["frontend", "cartservice"])["60"]["trace"]["end_known"]
    )


def test_unknown_status_must_leave_denominator():
    df = sample((-9000, 1000, 0), (0, 1000, 500), (1000, 1000, 200), (2000, 1000, None))
    x = s.extract(df, CUT, ["cartservice"])["60"]["trace"]
    assert x["end_old"]["best"] == 7.67
    assert x["end_known"]["best"] == 6
    assert x["end_p90"]["best"] == 1
    assert x["end_known"]["known"] == [1, 2]
    assert x["end_known"]["errors"] == [0, 1]
    assert not x["end_known"]["fallback"]
    assert x["end_known"]["pick"] == "cartservice"
    assert x["end_known"]["low"]


def test_unknown_side_uses_latency_and_empty_window_abstains():
    frame = sample((-8000, 1000, None), (0, 2000, 500))
    v = s.extract(frame, CUT, ["cartservice"])["60"]["trace"]
    assert v["end_known"]["best"] == v["end_p90"]["best"] == 2
    assert v["end_known"]["fallback"]
    assert (
        s.extract(sample((601 * s.US, 1000, 400)), CUT, [])["600"]["trace"][
            "end_known"
        ]["reason"]
        == "empty"
    )
    with pytest.raises(ValueError):
        s.extract(frame, CUT, [], {"best": -1})


def test_tie_mapping_and_partial_pairs():
    p = [10, 8, 4, 6, 5.0]
    a = [("x", "z", [p, p]), ("y", "t", [p, p]), ("y", "t", [None, p])]
    r = s.rank(a, "known", True)
    assert r["reason"] == "tie" and r["pick"] is None
    assert not r["low"] and r["ties"] == 2
    assert s.rank(a[1:], "known", True)["second"] is None
    assert s.change([p, None], "old", True) == 0


def test_negative_duration_rejected():
    with pytest.raises(ValueError):
        s.extract(sample((-2000, -1, 200)), CUT, [])
