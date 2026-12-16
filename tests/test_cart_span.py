"""Fabricated SDK counters. The Go panel is run only with explicitly supplied local sources."""

import json
from copy import deepcopy

import pytest

from experiments.business import cart_span as s


def panel():
    rows = []
    for arm, begin, finish, linked in [
        ("plain", "00000", "00000", "00000"),
        ("outer", "00111", "00111", "00111"),
        ("inner", "00011", "00011", "00011"),
        ("stats", "11111", "00111", "00111"),
        ("unsampled", "00000", "00000", "00000"),
        ("detached", "00111", "00111", "00000"),
    ]:
        for i in range(5):
            reg = ("Payment", "Recommendation", "Shipping", "Shipping", "Shipping")[i]
            ok = i == 4
            server = int(finish[i])
            rows.append(
                {
                    "Arm": arm,
                    "Registry": f"hipstershop.{reg}Service",
                    "Tap": 1,
                    "TapLinked": True,
                    "Admitted": int(i >= 2),
                    "Entered": int(i >= 3),
                    "Tags": 1,
                    "Headers": 1,
                    "Begin": int(i >= 2),
                    "End": int(i >= 2),
                    "HTTP": 200 if ok else 500,
                    "ClientStart": 1,
                    "ClientEnd": 1,
                    "ClientStatus": 0 if ok else 12,
                    "ClientOTel": "Unset" if ok else "Error",
                    "ServerStart": int(begin[i]),
                    "ServerEnd": server,
                    "ServerStatus": (0 if ok else 12) if server else -1,
                    "ServerOTel": ("Unset" if ok else "Error") if server else "",
                    "Exported": server,
                    "StartLinked": bool(int(linked[i])) or arm == "stats",
                    "ServerLinked": bool(int(linked[i])),
                }
            )
    return rows


def test_instrumentation_location_and_propagation_are_not_interchangeable():
    data = panel()
    before = deepcopy(data)
    report = s.measure(data)
    assert data == before
    summary = report["summary"]
    assert summary["TapLinked"] == summary["Headers"] == summary["ClientEnd"] == 30
    assert summary["ServerStart"] == 13 and summary["ServerLinked"] == 8
    assert summary["started_not_ended"] == 2 and summary["exported_not_linked"] == 3
    arms = report["arms"]
    assert arms["outer"]["interceptor"]["Exported"] == 1
    assert arms["inner"]["interceptor"]["Exported"] == 0
    assert arms["stats"]["payment"]["StartLinked"] and not arms["stats"]["payment"]["ServerEnd"]
    assert arms["unsampled"]["ok"]["Entered"] and not arms["unsampled"]["ok"]["ServerStart"]


@pytest.mark.parametrize(
    ("i", "key", "value"),
    [
        (0, "Tap", True),
        (1, "Registry", "hipstershop.PaymentService"),
        (2, "Admitted", 0),
        (4, "ClientOTel", "Error"),
        (5, "ServerStart", 1),
        (6, "TapLinked", False),
        (7, "Entered", 1),
        (8, "ClientStatus", 500),
        (9, "ServerStatus", 200),
        (12, "Exported", 1),
        (13, "ServerEnd", 2),
        (14, "traceparent", "private"),
        (15, "Headers", 0),
        (15, "ServerEnd", 1),
        (16, "StartLinked", False),
        (16, "Begin", 1),
        (17, "End", 0),
        (18, "Tags", 0),
        (19, "ServerOTel", "Error"),
        (24, "ServerStart", 1),
        (28, "ServerLinked", True),
        (29, "StartLinked", True),
    ],
)
def test_no_hidden_extra_fields_or_inconsistent_boundaries(i, key, value):
    data = panel()
    data[i][key] = value
    with pytest.raises(ValueError):
        s.measure(data)


def test_same_records_required_on_every_repeat_and_new_output_only(monkeypatch, tmp_path):
    out = tmp_path / "report.json"
    args = ["--source", str(tmp_path), "--out", str(out), "--repeats", "2"]
    runs = iter([panel(), panel()[1:], panel(), panel()])
    monkeypatch.setattr(s, "capture", lambda source: next(runs))
    with pytest.raises(SystemExit):
        s.main(args)
    assert not out.exists()
    s.main(args)
    before = out.read_bytes()
    assert json.loads(before)["summary"]["Exported"] == 11
    with pytest.raises(SystemExit):
        s.main(args)
    assert out.read_bytes() == before
