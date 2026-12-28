import json

import pytest

from scripts import request_lookup_demand as d

RID = "deadbeef-9876-4321-aaaa-0123456789ab"
SID = "00000000-0000-0000-0000-000000000000"
PAGE = {
    "total": 9,
    "matched": 5,
    "excluded": 2,
    "available": 3,
    "shown": 2,
    "multiple_containers": False,
}
PARAMS = {"pod_name": "frontend-a", "filter": None}
ROW = {
    "http.req.id": RID,
    "session": SID,
    "message": "request complete",
    "timestamp": "2020-01-01T00:00:00Z",
}


@pytest.mark.parametrize(
    ("updates", "result"),
    [
        ({}, (True, False, True, True)),
        ({"available": 2}, (True, True, False, True)),
        ({"available": 0, "shown": 0, "excluded": 5}, (True, False, False, True)),
        ({"matched": 2, "available": 2, "excluded": 0}, (False, False, False, False)),
    ],
)
def test_counts(updates, result):
    assert d.counts(PAGE | updates) == result


def test_zero_and_invalid():
    assert d.counts({"total": 3, "matched": 3, "excluded": 0}) == (
        True,
        True,
        False,
        False,
    )
    with pytest.raises(ValueError):
        d.counts(PAGE | {"excluded": 4})


def test_id_not_recovered_from_name_or_collision():
    assert d.target("health", [RID], [SID]) == (None, None)
    assert d.target(RID, [RID], [SID]) == ("request", RID)
    assert d.target(SID[:8], [RID], [SID]) == ("session", SID)
    assert d.target(RID[:8], [RID, RID[:-1] + "f"], [SID])[0] == "ambiguous"
    assert d.target(RID[:8], [RID], [RID])[0] == "ambiguous"


@pytest.mark.parametrize(
    "row",
    [
        {"app": "other"},
        {"container": "log-shipper"},
        {"pod": "frontend-b"},
        {"timestamp": None},
        {"http.req.id": RID[:8]},
    ],
)
def test_other_source(row):
    assert not list(d.events(PARAMS, PAGE, json.dumps(ROW | row)))


def test_multi_or_duplicate_key():
    assert not list(
        d.events(PARAMS, PAGE | {"multiple_containers": True}, json.dumps(ROW))
    )
    assert not list(
        d.events(PARAMS, PAGE, json.dumps(ROW)[:-1] + ',"message":"other"}')
    )


def test_history(monkeypatch):
    history = []
    for i in range(3):
        fn = {"name": d.source.LOG, "arguments": "{}"}
        history.extend(
            [
                {"role": "assistant", "tool_calls": [{"id": str(i), "function": fn}]},
                {"role": "tool", "tool_call_id": str(i)},
            ]
        )

    def read(c, r):
        p = PARAMS | {"filter": (None, RID[:8], SID)[int(c["id"])]}
        return p, PAGE, json.dumps(ROW)

    monkeypatch.setattr(d, "read", read)
    monkeypatch.setattr(
        d.source, "receipts", lambda *_: [(i, i + 1, "equal") for i in range(3)]
    )
    totals = d.inventory(history, [])
    assert (
        totals["request_filters"]
        == totals["prior_complete"]
        == totals["session_filters"]
        == 1
    )
    assert totals["front_ids"] == 1
    assert not totals["multi_event"]
    monkeypatch.setattr(d.source, "receipts", lambda *_: [(1, 2, "equal")] * 3)
    with pytest.raises(ValueError, match="unmatched"):
        d.inventory(history, [])
