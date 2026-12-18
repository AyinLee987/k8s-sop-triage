"""An overlapping application timestamp never identifies a dropped container log."""

import json
from copy import deepcopy
from datetime import datetime

import log_null_followups as study
import pytest
from test_log_funnel import STAMP, page
from test_log_handoff_pages import record
from test_log_stages import page as empty

from triage import log_preview, log_stages, log_time

_SECOND = int(datetime.fromisoformat(STAMP).timestamp()) - 1
_ROW = {
    "name": "recommendationservice-server",
    "message": "[Recv ListRecommendations] product_ids=['ABCDEF1234']",
    "taskName": None,
    "severity": "INFO",
    "timestamp": _SECOND,
}


def _line(**fields):
    return json.dumps({**_ROW, **fields})


def _original():
    return page(total=215, excluded=213, available=2, include=None, limit=None)


def _known(*lines):
    params, body = page(
        total=len(lines),
        excluded=0,
        available=len(lines),
        include=None,
        exclude=None,
        limit=None,
    )
    _, footer = log_preview.split_output(body)
    return params, "\n".join(lines) + "\n" + footer


def test_preserve_one_nanosecond_and_classify_independent_signals():
    line = _line().replace(str(_SECOND), str(_SECOND) + ".000000001")
    stamp, level, event = study._marker(line)
    assert stamp == _SECOND * log_time.NS + 1
    assert level == "other" and event
    assert study._marker(_line(message="private", severity="WARNING")) == (
        _SECOND * log_time.NS,
        "alert",
        False,
    )
    assert study._marker(_line(taskName="runner")) is None


@pytest.mark.parametrize(
    "line",
    [
        _line(message="NullPointerException"),
        _line(taskName="null"),
        _line(level="INFO"),
        _line(timestamp=False),
        _line(timestamp=0),
        _line(timestamp=2**32),
        _line().replace(str(_SECOND), str(_SECOND) + ".0000000001"),
        _line(severity="cannot-classify"),
        _line()[:-1] + ', "taskName": "private"}',
        _line() + "\n" + _line(),
        "null",
    ],
)
def test_unexplained_occurrences_cannot_be_attributed_to_one_field(line):
    with pytest.raises(ValueError):
        study._marker(line)


def test_count_page_positions_once_across_peer_pairs_without_deduplicating_by_text():
    peer = _known(_line(), _line(), _line(message="private"))
    raw = record(("success", _original()), ("success", peer), ("success", _original()))
    before = deepcopy(raw)
    counts, cases = study._trace(raw["messages"], raw["tool_calls"])
    assert raw == before and "private" not in json.dumps(cases)
    assert counts["removed"] == 2 and counts["pairs"] == 4
    assert counts["pages_with_task_null"] == 1
    assert counts["task_null_rows"] == counts["weak_overlap_rows"] == 3
    assert counts["recognized_list_rows"] == 2 and counts["alert_rows"] == 0
    assert counts["originals_with_single_overlap"] == 2
    assert {
        pair["order"] for case in cases for pair in case["peers"] if pair["task_null"]
    } == {"earlier", "later"}


def test_aggregate_source_or_wrong_execution_second_cannot_establish_strong_overlap():
    params, body = _known(_line())
    prefix = params["pod_name"] + "/server: "
    multi = prefix + body.replace(
        "Total logs found", "- Container(s): Multiple containers\nTotal logs found"
    )
    raw = record(("success", _original()), ("success", (params, multi)))
    counts, _ = study._trace(raw["messages"], raw["tool_calls"])
    assert (
        counts["weak_overlap_rows"] == 1 and not counts["originals_with_single_overlap"]
    )
    earlier = multi.replace(STAMP, "2025-12-31T23:59:58Z")
    raw = record(("success", _original()), ("success", (params, earlier)))
    with pytest.raises(ValueError):
        study._trace(raw["messages"], raw["tool_calls"])


def test_only_verified_suggestions_may_contain_generic_container_text():
    params, text = empty(total=5, matched=5, excluded=5, filter=None)
    block = "\n".join(log_stages._hints(params, 5))
    _, footer = log_preview.split_output(text)
    end = footer.rindex("=" * 80)
    footer = footer[:end] + block + "\n" + footer[end:]
    assert study._window(params, footer, False)[2]
    for changed in (
        footer.replace("Container might", "Container other might"),
        footer.replace("- Pod:", "- Pod: other\n- Pod:"),
        footer.replace("to now", "to -10"),
        footer.replace("Display:", "- Container: rogue\nDisplay:"),
    ):
        with pytest.raises(ValueError):
            study._window(params, changed, False)
