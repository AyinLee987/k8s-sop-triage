"""Report questions stay local, and the archive can independently veto them."""

from copy import deepcopy

import pytest
from test_incident_overview import _page
from test_restart_claim import case
from test_trajectory_draft import load, prepare_one

from triage import incident_overview, reviewer, trajectory

TITLE = "重启计数覆盖了哪些容器"


def _sample():
    raw = case()
    calls = raw["tool_calls"]
    calls[0], calls[1] = calls[1], calls[0]
    return raw


def test_local_report_uses_three_distinct_ordinals_only_for_a_verified_table(tmp_path):
    raw = _sample()
    original = deepcopy(raw)
    src, batch, spec = prepare_one(tmp_path, raw)
    text = _page(batch)
    assert text.count(TITLE) == 1 and "第 3 轮 not_causes.0.why" in text
    assert "请求 #1、回包 #3" in text and "归档调用 #2" in text and "第 2 轮起可见" in text
    assert "private" not in text and "restartCount" not in text and "仅凭此表无法确认" in text
    assert raw == load(src) == original
    ticket = spec.parent.name
    packet = load(batch / "packets" / f"{ticket}.json")
    assert packet == reviewer.packet(trajectory.review(original), ticket)
    assert TITLE not in repr(packet) and "restart_check" not in repr(packet)


@pytest.mark.parametrize(
    "problem",
    [
        "id",
        "omitted",
        "params",
        "status",
        "data",
        "images",
        "turn",
        "visible",
        "answer",
        "calls",
        "compressed",
        "mode",
        "metadata",
        "version",
        "state",
        "unterminated",
    ],
)
def test_omit_if_archive_or_replay_disagrees(problem):
    raw = _sample()
    trace = trajectory.review(raw)
    assert incident_overview._restart(raw, trace)
    calls = raw["tool_calls"]
    result = calls[1]["result"]
    if problem == "id":
        calls[1]["tool_call_id"] = calls[0]["tool_call_id"]
    elif problem == "omitted":
        calls.pop(1)
    elif problem == "params":
        result["params"]["label_selector"] = "secret"
    elif problem == "status":
        result["status"] = "error"
    elif problem == "data":
        result["data"] = result["data"].replace("private-1 0", "private-1 1")
    elif problem == "images":
        result["images"] = ["private"]
    elif problem == "turn":
        trace["turns"] += 1
    elif problem == "visible":
        trace["events"][1]["visible_from"] += 1
    elif problem == "answer":
        raw["result"] += " "
    elif problem == "calls":
        raw["num_llm_calls"] += 1
    elif problem == "compressed":
        raw["num_compactions"] = 1
    elif problem == "mode":
        raw["coach_feedback_mode"] = None
    elif problem == "metadata":
        raw["metadata"] = {"coach_feedback_mode": None}
    elif problem == "version":
        raw["prompt_version"] = "v3"
    elif problem == "state":
        trace["state"] = "abstain"
    else:
        raw["messages"].pop()
    original = deepcopy((raw, trace))
    assert not incident_overview._restart(raw, trace)
    assert (raw, trace) == original
