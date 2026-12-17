"""The second scheduled read must remain unchanged and a refusal is never fresh evidence."""

import json

import pytest

from scripts import dispatch_stream_retries as trial
from triage import dispatch_budget, log_retry, query_arguments, tool_evidence


@pytest.mark.parametrize("kind", ("jq", "table"))
@pytest.mark.parametrize("omit", (True, False))
def test_only_the_first_call_is_repaired(kind, omit):
    early, late = trial._requests(kind, omit, False)
    fixed, second = trial._requests(kind, omit, True)
    assert late == second
    assert dispatch_budget.observe([early]) == dispatch_budget.Opportunity("candidate", 1, 1, "quote_" + kind)
    assert dispatch_budget.observe([fixed]).state == "none"
    initial = early["tool_calls"][0]["function"]
    corrected = fixed["tool_calls"][0]["function"]
    retry = late["tool_calls"][0]["function"]
    issue = query_arguments.diagnose(kind, initial["arguments"])
    assert issue.quoted == corrected["arguments"]
    assert tool_evidence.parameters_match(initial["name"], issue.params, json.loads(retry["arguments"]))
    assert (corrected["arguments"] == retry["arguments"]) != omit


def _refusal(kind):
    row = trial._requests(kind, True, False)[1]["tool_calls"][0]
    name = row["function"]["name"]
    params = json.loads(row["function"]["arguments"])
    meta = {"tool_call_id": row["id"], "tool_name": name}
    text = (
        tool_evidence._ECHO
        + json.dumps(params)
        + tool_evidence._END
        + tool_evidence._META
        + json.dumps(meta)
        + log_retry.REPEAT_TEXT
        + ":\n\n"
    )
    reply = {"role": "tool", "name": name, "tool_call_id": row["id"], "content": text}
    client = {**meta, "result": {"params": params, "status": "error", "error": log_retry.REPEAT_TEXT}}
    return row, reply, client


@pytest.mark.parametrize("kind", ("table", "jq"))
@pytest.mark.parametrize("damage", ("body", "changed", "prior", "tool", "id", "no_error", "error", "ok"))
def test_must_bind_visible_refusal_to_the_exact_failed_call(kind, damage):
    row, reply, client = _refusal(kind)
    if damage == "body":
        reply["content"] += "noise"
    if damage == "changed":
        client["result"]["params"]["kind"] = "services"
    if damage == "prior":
        client["result"]["data"] = "old"
    if damage == "tool":
        reply["name"] = "other"
    if damage == "id":
        client["tool_call_id"] = "previous"
    if damage == "no_error":
        client["result"]["status"] = "success"
    if damage == "error":
        client["result"]["error"] = "timeout"
    assert trial._refused(row, reply, client) == (damage == "ok")


def test_report_write_is_exclusive(tmp_path, monkeypatch):
    path = tmp_path / "output"
    path.write_text("existing", encoding="utf8")
    monkeypatch.setattr(trial, "reproduce", lambda *args: pytest.fail("unnecessary experiment"))
    with pytest.raises(SystemExit) as stop:
        trial.main(["--source", "a", "--jq", "b", "--cache-source", "c", "--out", str(path)])
    assert stop.value.code == 2 and path.read_text(encoding="utf8") == "existing"
