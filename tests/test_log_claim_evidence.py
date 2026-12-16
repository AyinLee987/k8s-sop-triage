"""Synthetic log failures and terminal subjects. No source files or graders required."""

import json
from copy import deepcopy

import pytest
from test_log_arguments import ERR, FIXED, SECRET, broken
from test_tool_followup_log import _PRIVATE, example
from test_trajectory_cost import fixture, result

from scripts import log_claim_review as cli
from triage import log_claim_evidence as evidence


def _pilot():
    raw = example()
    ledger = fixture([result()], [result()])
    for marker, message in zip(ledger["messages"][2:], raw["messages"], strict=True):
        message["token_count"] = marker["token_count"]
    raw["messages"] = ledger["messages"][:2] + raw["messages"]
    return {**ledger, **raw, "prompt_version": "v4"}


def _one(raw):
    before = deepcopy(raw)
    data = evidence.audit(raw)
    assert raw == before and data["state"] == "ready"
    [row] = data["rows"]
    serialized = json.dumps(data, ensure_ascii=False)
    for marker in (
        ERR,
        SECRET,
        _PRIVATE,
        "2025-",
        "shippingservice-x",
        "tool_call_id",
        "private-",
        FIXED["filter"],
    ):
        assert marker not in serialized
    return row


def _terminal(raw, roots, ruled_out):
    report = {
        "root_causes": [{"object": name, "cause": "private-note"} for name in roots],
        "not_causes": [{"object": name, "why": "private-logs"} for name in ruled_out],
    }
    raw["messages"][-1]["content"] = raw["result"] = json.dumps(report)
    return raw


def test_mixed_objects_and_changed_retry_do_not_establish_a_direct_service_claim():
    raw = example({"limit": 60})
    raw["tool_calls"].reverse()
    row = _one(raw)
    assert row["call"] == 2 and row["status"] == "changed"
    assert row["claims"] == [{"id": "not_causes.0", "relation": "group_mention", "mentions_logs": True}]
    [p] = row["pages"]
    assert p["call"] == 1 and p["same_pod"] and p["phase"] == "later"
    assert not p["exact"] and p["changed"] == ["limit"]


@pytest.mark.parametrize("timing", ["prior", "parallel", "later"])
def test_turn_of_receipt_decides_whether_the_same_parameters_count_as_followup(timing):
    raw = example(same_turn=timing == "parallel")
    if timing == "prior":
        m = raw["messages"]
        m[:4] = m[2:4] + m[:2]
    row = _one(raw)
    [page] = row["pages"]
    assert page["phase"] == timing and page["exact"]
    assert (row["status"] == "exact") == (timing == "later")
    assert page["shown"] == page["available"] == 1 and not page["omitted"]


def test_earlier_response_cannot_be_replaced_with_a_later_exact_match():
    raw = example({}, {"limit": 60}, {})
    m = raw["messages"]
    m[:4] = m[2:4] + m[:2]
    row = _one(raw)
    assert row["status"] == "exact"
    assert [(p["phase"], p["call"], p["exact"]) for p in row["pages"]] == [
        ("prior", 2, True),
        ("later", 3, False),
        ("later", 4, True),
    ]


def test_other_pod_is_visible_but_does_not_fill_the_gap():
    pod = "shippingservice-123456789-abcde"
    raw = _terminal(
        example({"pod_name": pod}),
        ["shippingservice", "checkoutservice (shippingservice)"],
        ["boutique/pod/" + pod, "boutique/service/shippingservice", "shippingservice private-note"],
    )
    row = _one(raw)
    assert row["status"] == "unseen"
    assert [c["relation"] for c in row["claims"]] == ["literal", "other_pod", "qualified", "mention"]
    assert row["claims"][0]["id"] == "root_causes.0"
    [other] = row["pages"]
    assert not other["same_pod"] and "exact" not in other and pod not in json.dumps(row)


def test_missing_value_cannot_match_a_null_query():
    row = _one(example({"filter": None}, first=broken(replacement="")))
    assert row["status"] == "unknown_value" and not row["pages"][0]["exact"]
    assert row["pages"][0]["changed"] == []


@pytest.mark.parametrize("damage", ["id", "tool", "result", "body", "params", "status", "images"])
def test_a_conflicting_later_page_is_never_cited(damage):
    raw = example()
    target = raw["tool_calls"][1]
    if damage == "id":
        target["result"]["tool_call_id"] = "private-id"
    elif damage == "tool":
        target["name"] = "private-tool"
    elif damage == "result":
        target["result"]["result"] = {}
    elif damage == "params":
        target["result"]["params"]["limit"] = 1
    elif damage == "status":
        target["status"] = "error"
    elif damage == "images":
        target["images"] = ["private-image"]
    else:
        target["result"]["data"] += "private-tail"
    row = _one(raw)
    assert not row["pages"] and row["status"] == "unseen"


@pytest.mark.parametrize("damage", ["mapping", "damaged", "history", "new_mode", "terminal"])
def test_untrusted_sources_never_enter_claim_review(damage):
    raw = example()
    if damage == "mapping":
        raw["tool_calls"][0]["result"]["tool_call_id"] = "private-other"
    elif damage == "damaged":
        raw["messages"][0]["tool_calls"][0]["arguments"] = "private-other"
    elif damage == "history":
        raw["conversation_history"] = deepcopy(raw["messages"])
        raw["conversation_history"][1]["content"] = "private-note"
    elif damage == "new_mode":
        raw["log_feedback_mode"] = "private-other"
    else:
        raw["result"] = "private-other"
    assert evidence.audit(raw) == {"state": "abstain", "rows": []}


def test_whitelisted_cli_pairs_same_log_failure_with_cost_audit(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(cli.trajectory_cost, "DEFAULT", tmp_path)
    monkeypatch.setattr(cli.trajectory_cost, "FILES", ("FL02-r1.json",))
    source = tmp_path / "FL02-r1.json"
    source.write_text(json.dumps(_pilot()), encoding="utf8")
    cli.main(["--json"])
    data = json.loads(capsys.readouterr().out)
    assert data["summary"] == {
        "runs": 1,
        "reviewed": 1,
        "affected_runs": 1,
        "failures": 1,
        "after": {"exact": 1},
        "with_prior": 0,
        "with_later": 1,
        "same_pod_links": {"later": 1},
        "root_mentions": 0,
        "exclusion_mentions": 1,
        "log_mentions": 1,
    }
    text = cli.render(data)
    assert "后查等参" in text and "同组提及" in text and _PRIVATE not in text
    monkeypatch.setattr(cli.dispatch_comparison, "audit", lambda _: {"rows": []})
    with pytest.raises(SystemExit) as caught:
        cli.main([])
    assert caught.value.code == 2
    io = capsys.readouterr()
    assert not io.out and str(tmp_path) not in io.err and _PRIVATE not in io.err
