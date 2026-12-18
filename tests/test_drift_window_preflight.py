from __future__ import annotations

import pytest

from triage import log_window_preflight as preflight

UP, MS = preflight.MODES


def params(start=500, end=830, **updates):
    def stamp(t):
        return f"2025-01-01T00:00:{t // 1000:02}.{t % 1000:03}Z"

    return dict(
        {
            "namespace": "boutique",
            "pod_name": "frontend-synthetic",
            "filter": "match",
            "exclude_filter": None,
            "limit": 20,
            "start_time": stamp(start),
            "end_time": stamp(end),
        },
        **updates,
    )


def test_closed_intervals_are_not_emptiness_predictions():
    p = params()
    raw = preflight.predict(p, mode=UP)
    assert raw.disjoint and raw.offsets() == {"requested_ms": [500, 830], "effective_ms": [0, 0]}
    assert not preflight.predict(p, mode=MS).disjoint
    assert not preflight.predict(params(0, 830), mode=UP).disjoint
    assert not preflight.predict(params(998, 1000), mode=UP).disjoint
    assert not preflight.predict(params(500, 1500), mode=UP).disjoint
    assert preflight.predict(params(0, 1000), mode=UP).offsets()["effective_ms"] == [0, 1000]
    assert preflight.predict(params(1, 2), mode=UP).disjoint
    assert p == params() and "2025" not in repr(raw)


def test_same_instant_ignores_offset_and_trailing_zeroes():
    other = params(start_time="2025-01-01T08:00:00.500000000+08:00", end_time="2024-12-31T19:00:00.83-05:00")
    for mode in preflight.MODES:
        assert preflight.predict(other, mode=mode) == preflight.predict(params(), mode=mode)
        assert preflight.expansion(other, params(), mode=mode) is None


@pytest.mark.parametrize(
    "change",
    [
        {"start_time": "-2", "end_time": None},
        {"start_time": "2025-01-01T00:00:00.500001Z"},
        {"end_time": "2025-01-01T00:00:00.9-00:00"},
        {"start_time": "2025-01-01T00:00:00.500"},
        {"start_time": "0001-01-01T00:00:00Z"},
        {"end_time": "2100-01-01T00:00:00Z"},
        {"start_time": "2025-01-01T00:00:00.900Z"},
        {"end_time": "2025-01-01T00:00:00.5Z"},
        {"end_time": "null"},
        {"limit": True},
        {"exclude_filter": "null"},
        {"filter": "null"},
        {"previous": False},
        {"namespace": "other"},
        {"filter": 42},
    ],
)
def test_unknowns_do_not_create_alerts(change):
    for mode in preflight.MODES:
        assert preflight.predict(params(**change), mode=mode) is None
        assert preflight.expansion(params(), params(**change), mode=mode) is None


def test_retry_with_no_effect_on_the_filter():
    p = params()
    assert preflight.expansion(p, params(400, 950), mode=UP) == "unchanged"
    assert preflight.expansion(p, params(400, 950), mode=MS) == "expanded"
    for mode in preflight.MODES:
        assert preflight.expansion(p, params(0, 1000), mode=mode) == "expanded"
        for new in (
            params(500, 830),
            params(600, 920),
            params(600, 810),
            params(0, 1000, limit=1),
            params(0, 1000, pod_name="frontend-b"),
            params(0, 1000, filter=None),
        ):
            assert preflight.expansion(p, new, mode=mode) is None
    for mode in (None, "unknown", "", True):
        assert preflight.predict(p, mode=mode) is None
        assert preflight.expansion(p, params(0, 1000), mode=mode) is None


@pytest.mark.parametrize(
    ("local", "utc", "supported"),
    [
        ("2037-12-31T23:59:59.500-14:00", "2038-01-01T13:59:59.500Z", False),
        ("2000-01-01T00:00:00.500+14:00", "1999-12-31T10:00:00.500Z", False),
        ("1999-12-31T19:00:00.500-05:00", "2000-01-01T00:00:00.500Z", True),
        ("2038-01-01T00:00:00.500+08:00", "2037-12-31T16:00:00.500Z", True),
        ("2004-01-10T08:37:04.001-05:00", "2004-01-10T13:37:04.001Z", False),
    ],
)
def test_utc_range_and_float_roundtrip(local, utc, supported):
    def forecast(stamp, mode):
        return preflight.predict(
            params(start_time=stamp, end_time=stamp.replace(".500", ".830").replace(".001", ".830")),
            mode=mode,
        )

    for mode in preflight.MODES:
        got = forecast(local, mode)
        assert got == forecast(utc, mode)
        assert (got is not None) is supported
