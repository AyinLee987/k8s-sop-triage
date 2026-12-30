"""Input separation and positional replay for R303."""

import pytest
from test_drift_first_verified import _example
from test_endpoint_query import BAD_IP, IP, query
from test_tool_localization_query import _raw

from scripts import pilot_notice_freeze as pilot


def test_prediction_cannot_consume_the_future():
    def history():
        yield from _example()["messages"][:2]
        raise AssertionError("unexpected reply access")

    assert pilot.predict(history()) == {
        "state": "first",
        "phase": "draft",
        "turn": 1,
        "items": [{"issued": 2, "kind": "metadata_path"}],
    }


def test_same_batch_requires_all_replies_and_keeps_both_positions():
    history = _raw([query(IP, err=BAD_IP), query(IP, err=BAD_IP)])["messages"]
    with pytest.raises(ValueError):
        pilot.predict(history[:4])
    direct = pilot.predict(history)
    assert direct["phase"] == "reply" and [r["issued"] for r in direct["items"]] == [
        1,
        2,
    ]
    history[3], history[4] = history[4], history[3]
    assert pilot.predict(history) == direct


def test_damaged_prefix_is_retained_as_unverified():
    history = _example()["messages"]
    history[1]["tool_calls"][0]["function"]["name"] = ""
    assert pilot.predict(history) == {
        "state": "unverified",
        "turn": 1,
        "phase": "draft",
    }


def test_frozen_counts_and_source_integrity():
    rows = pilot.verified()
    assert (
        len(rows) == 18 and sum(r.get("phase") == "draft" for r in rows.values()) == 15
    )
    assert sum(r.get("phase") == "reply" for r in rows.values()) == 2
    assert sum(r["state"] == "quiet" for r in rows.values()) == 1
