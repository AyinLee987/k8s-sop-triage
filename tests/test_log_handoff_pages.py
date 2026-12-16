"""Display counts are per linked, verified tool response even when the final report is absent."""

import json
from copy import deepcopy

import pytest
from test_log_funnel import page
from test_log_stages import page as empty
from test_trajectory_review import log_trace

from triage import log_handoff as h
from triage import log_preview, trajectory


def record(*pages):
    raw = log_trace(*[[(status, params, text)] for status, (params, text) in pages])
    for i, (status, (params, text)) in enumerate(pages):
        call = raw["tool_calls"][i]
        result = call["result"]
        result.update(params=deepcopy(params), data=text, return_code=0)
        reply = raw["messages"][2 * i + 1]
        reply["name"] = call["tool_name"]
        meta = {k: call[k] for k in ("tool_name", "tool_call_id")}
        reply["content"] = (
            f"Params used for the tool call: {json.dumps(params)}. The tool call output follows on the next line.\ntool_call_metadata={json.dumps(meta)}"
            + text
        )
    return raw


def test_omission_selection_and_empty_page_are_separate_and_do_not_expose_identifiers():
    raw = record(("success", page(limit=1)), ("success", page(limit=None)), ("no_data", empty()))
    before = deepcopy(raw)
    result = h.inspect(raw)
    a, b, c = result["rows"]
    assert (a["visible_from"], b["visible_from"], c["visible_from"]) == (2, 3, 4)
    assert (a["shown"], a["available"], a["omitted"], a["total"]) == (1, 32, 31, 1200)
    assert a["target"] == b["target"] and b["target"] != c["target"]
    assert b["shown"] == 32 and b["state"] == "displayed"
    assert c["state"] == "empty" and c["available"] == c["shown"] == c["omitted"] == 0
    assert h.summary(result) == {
        "calls": 3,
        "omitted": 1,
        "displayed": 1,
        "empty": 1,
        "error": 0,
        "unverified": 0,
        "mixed": 0,
        "mixed_omitted": 0,
        "selection_only": 1,
    }
    text = h.markdown(result)
    assert "1 / 32" in text and "32 / 32" in text and "空页" in text and "0 / 0" not in text
    for secret in ("private", "tool_call_id", "frontend-", "boutique", "2026-", "-60"):
        assert secret not in text + json.dumps(result)
    assert before == raw


def test_mixed_containers_are_counted_only_as_an_aggregate():
    params, text = page()
    text = text.replace("Total logs found", "- Container(s): Multiple containers\nTotal logs found")
    raw = record(("success", (params, text)))
    result = h.inspect(raw)
    assert h.summary(result)["mixed_omitted"] == 1
    assert "多容器" in h.markdown(result)


@pytest.mark.parametrize(
    "change",
    ["archive", "pattern", "header", "shadow", "clipped", "echo", "code", "status", "bare", "wrong_target"],
)
def test_no_counter_for_conflicts_or_clipped_pages(change):
    params, body = page()
    if change == "clipped":
        body = log_preview.TRUNCATION_PREFIX + "\n" + body.partition("\n")[2]
    if change == "header":
        body = body.replace("1,200", "2,200")
    if change == "wrong_target":
        body = body.replace(params["pod_name"], "frontend-other")
    raw = record(("success", (params, body)))
    reply = raw["messages"][1]
    saved = raw["tool_calls"][0]["result"]
    if change == "archive":
        saved["data"] += " altered"
    if change == "pattern":
        saved["params"]["filter"] = "other"
    if change == "shadow":
        raw["messages"][0]["tool_calls"][0]["function"]["function_call"] = {}
    if change == "echo":
        reply["content"] = reply["content"].replace("boutique", "elsewhere", 1)
    if change == "code":
        saved["return_code"] = False
    if change == "status":
        reply["status"] = "error"
    if change == "bare":
        reply["content"] = body
    result = h.inspect(raw)
    if result:
        [row] = result["rows"]
        assert set(row) == {"call", "turn", "visible_from", "state"} and row["state"] == "unverified"


def test_supported_omitted_optional_exclusion_and_mixed_time_qualify_for_display_only():
    params, text = page(exclude=None, excluded=0)
    raw = record(("success", (params, text)))
    req = raw["messages"][0]["tool_calls"][0]["function"]
    req["arguments"] = json.dumps({k: v for k, v in params.items() if k != "exclude_filter"})
    assert h.inspect(raw)["rows"][0]["state"] == "omitted"
    params["end_time"] = "-10"
    text = text.replace("to now (UTC)", "to -10 (UTC)")
    assert h.inspect(record(("success", (params, text))))["rows"][0]["state"] == "omitted"


def test_changed_trace_and_duplicate_replies_are_not_authority():
    raw = record(("success", page()))
    trace = trajectory.review(raw)
    trace["events"][0]["target"] = 231
    assert not h.inspect(raw, trace)
    raw["messages"].insert(2, deepcopy(raw["messages"][1]))
    assert h.inspect(raw) is None
    assert not h.markdown(None)
