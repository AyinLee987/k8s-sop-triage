import json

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
