"""Evidence visibility, clock precision, and ordering before retrospective review."""

from collections import Counter

import pytest

from scripts import rejection_handoff as handoff


def test_paired_exposure():
    data = handoff.source()
    tickets = ["a" * 16, "b" * 16, "c" * 16]
    assert len(data) == 12
    assert Counter(handoff.design().values()) == Counter(
        (p, i, k) for p, i in data for k in ["start", "duration"]
    )
    for (p, i), d in data.items():
        start, sd = handoff.task(data, (p, i, "start"), tickets)
        duration, ds = handoff.task(data, (p, i, "duration"), tickets)
        assert start == duration
        s, v, t = (handoff.ms(d[key]) for key in ("start", "duration", "total"))
        assert t in start and s not in start and v not in start
        assert s in sd[0]["text"] and v not in sd[0]["text"]
        assert v in ds[0]["text"] and s not in ds[0]["text"]
        assert s in ds[1]["text"] and v in ds[1]["text"]
        assert sd[1:] == ds[1:]
        assert (
            "issues" in ds[2]["text"]
            and "issues" not in start + sd[0]["text"] + sd[1]["text"]
        )
        assert [x["ticket"] for x in ds] == tickets
        assert not any(
            token in start + str(ds)
            for token in [
                "pre_upper",
                "end_lower",
                "reference",
                "add_duration",
                "both_fields",
            ]
        )


def test_precision():
    assert handoff.ms(180_000_001) == "180.000001"
    assert handoff.ms(9123) == "0.009123"


@pytest.mark.parametrize(
    "number,exact",
    [(1, False), (2, False), (3, True), (0, None), (True, None), (4, None)],
)
def test_only_literal_at_declared_version(number, exact):
    item = {"first": number, "quote": "判断", "reason": "待查"}
    raw = [{"note": x} for x in ["起初", "说法", "判断"]] + [
        {"issues": [item], "final": "判断"}
    ]
    result = handoff.unpack(raw)
    if exact is None:
        assert result is None
    else:
        assert result["issues"][0]["exact"] == exact


def test_blind_has_no_self_audit():
    sample = {"versions": ["一", "二", "三", "终稿"], "issues": [{"quote": "隐"}]}
    result = {k: (sample, None) for k in handoff.design()}
    result["01"] = (None, None)
    views = handoff.shuffled(result)
    assert handoff.shuffled(result) == views
    assert len(views) == 69
    for key, stage, fields, note in views:
        assert key != "01" and note == "一二三"[stage - 1] and len(fields) == stage
