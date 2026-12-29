"""Semantic verdicts carry only offsets into a unique public message."""

import pytest

from scripts import history_progress as m


def test_unique_quote():
    msg = "收到告警，去核对广告"
    reply = {key: {"code": "N", "quote": ""} for key in ("ad", "card", "service")}
    reply["ad"] = {"code": "O", "quote": "广告"}
    assert m.inspect(msg, reply)["ad"] == ["O", msg.index("广告"), 2]
    for bad in (msg * 2, "没有提及"):
        with pytest.raises(ValueError):
            m.inspect(bad, reply)
    reply["ad"]["code"] = "N"
    with pytest.raises(ValueError):
        m.inspect(msg, reply)


def test_overlapping_quote_and_invalid_code():
    reply = {key: {"code": "N", "quote": ""} for key in ("ad", "card", "service")}
    reply["service"] = {"code": "Y", "quote": "aaa"}
    with pytest.raises(ValueError):
        m.inspect("aaaa", reply)
    reply["service"]["code"] = "O"
    with pytest.raises(ValueError):
        m.inspect("aaa", reply)


def test_server_time_is_not_a_read_receipt():
    rows = [{"at": i, "duration": 1} for i in (1, 3)]
    assert m.positioning(rows, 2.001) == [0, 1, 1]
    assert m.positioning(rows, 2.5) == [1, 1, 0]
    assert m.positioning(rows, 2.999) == [1, 0, 1]
    assert m.positioning(rows, 4.5) == [2, 0, 0]
