"""Instant metrics report seconds. Query stamps are decimal nanoseconds on the millisecond grid."""

import pytest

from monitoring.logql import check
from monitoring.logql.local_loki import Local, QueryError

STAMP = 1797685920001000000


def _client(monkeypatch, at):
    client = Local(None, None)
    payload = (
        '{"status":"success","data":{"resultType":"vector","result":['
        '{"metric":{"pod":"a"},"value":[1797685920.001,"3"]},'
        '{"metric":{"pod":"b"},"value":[' + at + ',"2"]}]}}'
    ).encode()
    monkeypatch.setattr(client, "http", lambda *_: (200, payload))
    return client


@pytest.mark.parametrize(
    "at",
    [
        "1797685920",
        "1797685920.002",
        "1797685920.001000001",
        "1797685920.000999999",
        "true",
        "null",
        '"1797685920.001"',
    ],
)
def test_a_single_bad_instant_invalidates_the_whole_vector(monkeypatch, at):
    with pytest.raises(QueryError):
        _client(monkeypatch, at).query("metric", STAMP)


def test_seconds_with_trailing_zeros_are_accepted(monkeypatch):
    assert _client(monkeypatch, "1797685920.001000000").query("metric", STAMP) == [3, 2]


@pytest.mark.parametrize("stamp", [STAMP + 1, "1797685920001000000", True, 1797685920001000000.0])
def test_requests_must_be_integral_milliseconds_in_nanoseconds(monkeypatch, stamp):
    with pytest.raises(ValueError):
        _client(monkeypatch, "1797685920.001").query("metric", stamp)


def test_fixture_start_uses_millisecond_grid(monkeypatch):
    monkeypatch.setattr(check.time, "time_ns", lambda: STAMP + 999999)

    class Empty:
        def query(self, q, stamp):
            return []

    assert check.load(Empty(), {"empty": []}) == {"empty": STAMP - 10 * 10**9}
