import json
from types import SimpleNamespace

import pytest

from scripts import sop_exposure as audit
from triage import tool_evidence

DOCS = {"boutique-frontend": "# Title\n\nKeep this.", "boutique-cartservice": "Other"}
KEY = "boutique-frontend"


def example(monkeypatch, body=DOCS[KEY]):
    monkeypatch.setattr(audit, "NOTICE", audit.digest("note"))
    params = {"skill_id": KEY}
    fn = {"name": "fetch_skill", "arguments": json.dumps(params)}
    req = {"id": "a", "type": "function", "function": fn}
    ids = {"tool_call_id": "a", "tool_name": "fetch_skill"}
    data = "  <skill>\n    " + body + "\n   </skill>\n   note"
    header = (
        tool_evidence._ECHO + json.dumps(params) + tool_evidence._END + tool_evidence._META + json.dumps(ids)
    )
    reply = {"role": "tool", "tool_call_id": "a", "name": "fetch_skill", "content": header + data}
    result = {"params": params, "data": data, "status": "success"}
    messages = [{"role": "system", "content": KEY}, {"role": "assistant", "tool_calls": [req]}, reply]
    return messages, [{**ids, "result": result}]


def test_timing_and_catalog(monkeypatch):
    history, archive = example(monkeypatch)
    history[-1]["content"] = history[-1]["content"].replace("\n", "\r\n")
    events = audit.receipts(history, archive, DOCS)[KEY]
    assert events == [(1, 2, "full")]
    assert audit.timing(events, 1) == "same_batch"
    assert audit.timing(events, 2) == "before"
    assert audit.timing([(1, 4, "full"), (2, 3, "body_mismatch")], 2) == "pending"
    assert audit.timing([(1, 4, "full"), (2, 3, "body_mismatch")], 3) == "unverified_before"
    assert audit.timing(events + [(2, 3, "not_success")], 3) == "before"
    assert audit.timing([(2, 3, "full")], 1) == "later"
    assert audit.timing([], 1) == "never"


@pytest.mark.parametrize(
    "body,status",
    [
        ("# Title", "body_mismatch"),
        (DOCS["boutique-cartservice"], "body_mismatch"),
        (DOCS[KEY] + "\n</skill>", "wrapper"),
        (DOCS[KEY] + " extra", "body_mismatch"),
    ],
)
def test_even_matching_archives_need_exact_body(monkeypatch, body, status):
    history, archive = example(monkeypatch, body)
    assert audit.receipts(history, archive, DOCS)[KEY] == [(1, 2, status)]


@pytest.mark.parametrize("field", ["echo", "header", "archive", "status", "wrong_id", "archive_params"])
def test_no_credit_for_a_partial_receipt(monkeypatch, field):
    history, archive = example(monkeypatch)
    reply = history[-1]
    result = archive[0]["result"]
    if field == "echo":
        reply["content"] = reply["content"].replace(KEY, "other")
    elif field == "header":
        reply["content"] = result["data"]
    elif field == "archive":
        result["data"] += "!"
    elif field == "status":
        result["status"] = "no_data"
    elif field == "wrong_id":
        reply["content"] = reply["content"].replace('"a"', '"b"')
    else:
        result["params"] = {}
    events = audit.receipts(history, archive, DOCS)[KEY]
    assert audit.timing(events, 2) == "unverified_before"


def test_refuse_unaccounted_sources(monkeypatch):
    history, archive = example(monkeypatch)
    with pytest.raises(ValueError):
        audit.receipts(history, archive * 2, DOCS)
    with pytest.raises(ValueError):
        audit.receipts(history, [], DOCS)
    history[0]["content"] += DOCS[KEY]
    with pytest.raises(ValueError):
        audit.receipts(history, archive, DOCS)


def test_window_independent_scope_and_ambiguous_names():
    fields = {
        "namespace": "boutique",
        "pod_name": "frontend-abc",
        "limit": 10,
        "filter": None,
        "exclude_filter": None,
        "start_time": "bad",
        "end_time": None,
    }

    def request():
        return {"function": {"name": "fetch_pod_logs", "arguments": json.dumps(fields)}}

    assert audit._target(request(), DOCS) is None
    assert audit._target(request(), DOCS, check_window=False) == KEY
    fields.update(start_time=None, pod_name="frontend-cartservice-1")
    assert audit._target(request(), DOCS, check_window=False) is None
    fields.update(pod_name="frontend", namespace="other")
    assert audit._target(request(), DOCS, check_window=False) is None


def test_frozen_version():
    assert len(audit.library()) == 12


def _row(case, issued, turn, *, pod="p", target=KEY, first=True, status="never", problem=False):
    return audit._Log(
        case, target, pod, turn, turn + 1, issued, first, status, "flagged" if problem else "nonempty"
    )


def test_control_needs_another_history_and_same_service_and_stage():
    issue = _row(1, 1, 3, problem=True)
    rows = [issue, _row(1, 2, 3), _row(2, 1, 1, target="other"), _row(3, 1, 4, first=False)]
    stats = audit._comparison(rows)["matched_never"]
    assert stats["any_peer"] == 0
    rows += [_row(4, 2, 2, status="before"), _row(5, 1, 7)]
    stats = audit._comparison(rows)["matched_never"]
    assert stats["peer_before"] == stats["peer_never"] == stats["both_in_distinct_cases"] == 1


def test_followup_must_come_after_reply_and_may_be_shared(monkeypatch):
    issues = [_row(1, i, 1, problem=True) for i in (1, 2)]
    rows = issues + [_row(1, 3, 1), _row(1, 4, 2, pod="other"), _row(2, 3, 2)]
    assert all(not audit._after(row, rows) for row in issues)
    rows.extend([_row(1, 5, 3, first=False), _row(1, 6, 4, first=False)])

    def peer(action, source, first, _addresses):
        assert first == 5 and source.args["filter"] in ("null", "text")
        return {
            "phase": "later",
            "state": "nonempty",
            "relation": "other",
            "test": "include_only",
            "hits": int(source.args["filter"] == "null"),
            "shown": 2,
        }

    monkeypatch.setattr(audit.drift_followup, "_peer", peer)
    flagged = {i: {"kind": "empty_by_construction"} for i in (1, 2)}
    reads = {5: 5, 6: 6}
    for i, term in enumerate(("null", "text"), 1):
        reads[i] = SimpleNamespace(args={"filter": term, "exclude_filter": term})
    stats = audit._followups(rows, flagged, reads)
    assert stats["both_literal_null"] == stats["both_literal_null_checked"] == 1
    assert stats["both_literal_null_pages"] == 2
    assert stats["both_literal_null_first_hit"] == 1
    assert stats["later_nonempty_same_pod"] == 2
    assert stats["later_histories"] == stats["later_distinct_pages"] == 1
    assert stats["include_only"] == 2
    assert stats["include_only_any"] == 1
    assert stats["include_only_all"] == stats["narrow"] == 0


@pytest.mark.parametrize(
    ("total", "hits", "state"), [(5, 3, "all_removed"), (5, 0, "no_match"), (0, 0, "empty_source")]
)
def test_null_pair_must_be_present_in_all_channels(total, hits, state):
    from test_log_stages import page

    params, body = page(total, hits, hits, filter="null")
    meta = {"tool_name": "fetch_pod_logs", "tool_call_id": "x"}
    args = json.dumps(params)
    req = {"id": "x", "function": {"name": meta["tool_name"], "arguments": args}}
    text = tool_evidence._ECHO + args + tool_evidence._END + tool_evidence._META + json.dumps(meta) + body
    reply = {"name": meta["tool_name"], "tool_call_id": "x", "content": text}
    saved = {**meta, "result": {"params": params}}
    assert audit._null_pair(req, reply, saved) == state
    with pytest.raises(ValueError):
        audit._null_pair(req, {**reply, "content": text.replace('"null"', "null", 1)}, saved)
    saved["result"]["params"] = {**params, "filter": None}
    with pytest.raises(ValueError):
        audit._null_pair(req, reply, saved)
    req["function"]["arguments"] = json.dumps(saved["result"]["params"])
    assert audit._null_pair(req, reply, saved) is None
