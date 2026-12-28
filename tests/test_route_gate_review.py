import json
import sys
import time

import pytest

from scripts import route_gate_review as review


def test_controls_do_not_change_global_hook():
    before = sys.getprofile()
    good, bad, empty, exact, legacy = review.controls()
    assert sys.getprofile() is before
    assert good["table"] and exact["table"]
    assert bad["same_poll"] == "unreadable" and bad["eligible"]
    assert bad["first_failure"][0] == "_same_poll" and not bad["table"]
    assert empty["same_poll"] is False and empty["no_session"] == 1
    assert legacy["same_poll"] and not legacy["eligible"]
    assert legacy["first_failure"][0] == "eligible"
    assert all(
        bad["contrast"][k]
        for k in ("same_records", "same_summary", "same_reference", "table")
    )


@pytest.mark.parametrize(
    "extra", ["platform note", "[]", '{"id":1,"id":2}', "1", "not-json-here"]
)
def test_no_raw_content_or_repair(extra):
    line = json.dumps(
        {
            "message": "request complete",
            "http.req.id": "do-not-log",
            "session": "private",
            "http.req.path": "/",
            "http.req.method": "GET",
            "http.resp.status": 200,
            "http.resp.took_ms": 6,
            "timestamp": "2026-01-01T00:01:05Z",
        }
    )
    result = review.evaluate(f"{line}\n{line}\n{extra}", int(time.time()) - 3)
    assert result["duplicates"] == result["nonobjects"] == 1
    assert result["table"] is False and result["contrast"]["table"]
    assert result["contrast"]["same_reference"]
    assert "do-not-log" not in json.dumps(result) and "private" not in json.dumps(
        result
    )
    assert "platform note" not in json.dumps(result)
