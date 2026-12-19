"""The unseen prefix can contain anything. Select the pair before reading the reply."""

import json
from copy import deepcopy

import pytest
from test_decision_log_time import _END, _time
from test_drift_prefix_logs import _later
from test_tool_localization_query import _raw

from scripts import drift_followup_limits as audit
from triage import log_preview


def _rows(old, new, lines, available, multi=False):
    return audit._compare(
        old, new, {"available": available, "shown": len(lines), "multiple_containers": multi}, lines
    )


def test_added_only_when_absent_from_the_retained_suffix():
    assert _rows(1, 3, ["connection refused", "collector busy", "collector busy"], 20)["added"] == [
        "connection_refused"
    ]
    assert _rows(4, 3, ["connection refused", "normal", "normal"], 3)["added"] == []
    hidden = _rows(4, 3, ["connection refused", "normal", "normal"], 30)
    assert hidden == {"before": 4, "shown": 3, "available": 30, "state": "unseen", "same_limit": False}


def test_known_cooccurrence_excludes_mixed_containers_and_unrelated_ids():
    lines = [
        json.dumps({"message": "request error", "http.req.id": "x"}),
        json.dumps({"message": "request complete", "http.req.id": "x", "http.resp.status": 500}),
    ]
    assert _rows(1, 2, lines, 20)["new_cooccurrence"] is True
    assert "new_cooccurrence" not in _rows(1, 2, lines, 20, multi=True)
    lines[0] = lines[0].replace('"x"', '"y"')
    assert _rows(1, 2, lines, 20)["new_cooccurrence"] is False


@pytest.mark.parametrize("n", [None, True, 1.0, "2", -2, 0])
def test_unsupported_limits_and_bad_display(n):
    assert _rows(n, 1, ["x"], 1) == _rows(1, n, ["x"], 1) == {"state": "missing"}
    assert _rows(1, 1, [log_preview.TRUNCATION_PREFIX], 1) == _rows(1, 3, ["x"], 3) == {"state": "missing"}


def test_first_follow_up_receipt_cannot_be_replaced_by_a_later_success():
    h = _raw([_time({**_END, "start_time": "-300", "limit": 2})], [_later(limit=1)], [_later(limit=2)])[
        "messages"
    ]
    frozen = deepcopy(h)
    [link] = audit.inspect(h)
    assert (link["source"], link["current"], link["added"]) == (1, 2, [])
    assert h == frozen
    assert audit.inspect(h[:5]) == [{"source": 1, "current": 2, "state": "missing"}]
    for index in (3, 5):
        edited = deepcopy(h)
        edited[index]["content"] = "broken"
        assert audit.inspect(edited) == [{"source": 1, "current": 2, "state": "missing"}]
