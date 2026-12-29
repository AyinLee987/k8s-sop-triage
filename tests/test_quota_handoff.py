"""The four conditions differ only in which monitoring reports are available and order."""

import pytest

from scripts import quota_handoff as handoff


def test_frozen_inputs():
    batch = handoff.stage()
    assert batch.seal()["sign"] == handoff.SIGN
    raw = handoff.h.get(handoff.q.source.FILE)
    rows = handoff.q.check()["measurements"]
    for i in range(1, 8):
        a, b, c, d = [handoff.packet(raw, rows, i, arm) for arm in "ABCD"]
        assert a["工单"] == b["工单"] == c["工单"] == d["工单"]
        assert b["监控单"] == d["监控单"] + a["监控单"] == c["监控单"][::-1]
        assert d["监控单"][0]["时间毫秒"] == d["工单"]["采样时间毫秒"]
        assert a["监控单"][0]["时间毫秒"][0] > d["工单"]["采样时间毫秒"][1]
        for k in ("容器", "父组"):
            v = d["监控单"][0][k]
            assert (
                v["nr_throttled"][1] - v["nr_throttled"][0]
                == rows[i - 1]["leaf" if k == "容器" else "parent"][0]
            )


def test_wrong_positions_are_scored_as_answers_but_bad_types_are_rejected():
    row = {"millicores": 0, "both": "unknown", "basis": 3, "attributed": False}
    assert handoff.receive(row) == [0, "unknown", 3, False]
    for k, v in (
        ("millicores", False),
        ("basis", 1.0),
        ("attributed", 0),
        ("both", "n/a"),
    ):
        with pytest.raises(ValueError):
            handoff.receive({**row, k: v})
