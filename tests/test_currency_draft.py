"""Controlled, in-memory evidence editing with synthetic bound Holmes messages."""

import json
from copy import deepcopy

import pytest
from test_currency_timing import (
    FRONT,
    HOME_ID,
    LIST,
    MONEY,
    PRIVATE,
    currency,
    example,
    http,
    logs,
)
from test_log_funnel import POD, STAMP, page

from scripts import currency_draft as cli
from triage import currency_draft as edit
from triage import currency_timing, tool_evidence, trajectory


def _report(raw, report):
    raw["result"] = raw["messages"][-1]["content"] = json.dumps(report, ensure_ascii=False)


def bound(extra=(), *, reverse=False):
    raw = example()
    requests, answers, calls = [], [], []
    for n, (service, rows) in enumerate([*logs().items(), *extra], 1):
        ref = f"private-call-{n}"
        count = len(rows)
        params, template = page(
            total=count,
            matched=count,
            excluded=0,
            include=None,
            exclude=None,
            available=count,
            window=True,
            limit=count,
        )
        pod = service + "-private-pod"
        params["pod_name"] = pod
        footer = template.split("\n", count)[-1].replace(POD, pod).replace(STAMP, "2027-02-03T03:05:00Z")
        data = "\n".join([*map(json.dumps, rows), footer])
        name = "fetch_pod_logs"
        meta = {"tool_name": name, "tool_call_id": ref}
        args = json.dumps(params)
        requests.append({"id": ref, "function": {"name": name, "arguments": args}})
        body = tool_evidence._ECHO + args + tool_evidence._END + tool_evidence._META + json.dumps(meta) + data
        answers.append({"role": "tool", "name": name, "tool_call_id": ref, "content": body})
        calls.append({**meta, "result": {"data": data, "status": "success", "params": params}})
    raw["messages"] = [{"role": "assistant", "tool_calls": requests}, *reversed(answers), raw["messages"][-1]]
    raw["tool_calls"] = calls[::-1] if reverse else calls
    return raw


@pytest.mark.parametrize("reverse", [False, True])
@pytest.mark.parametrize("reorder", [False, True])
def test_only_two_indexed_fields_change_with_original_unchanged(reverse, reorder):
    raw = bound(reverse=reverse)
    report = trajectory.parse_report(raw)
    root = report["root_causes"][0]
    root.update(cause="private reason", confidence="high", alternatives=["private alternative"])
    home, wait = root["evidence"]
    root["evidence"] = [wait if reorder else home, PRIVATE, home if reorder else wait]
    report["root_causes"].insert(0, {"object": "frontend", "mechanism": "network", "cause": "private"})
    report["not_causes"].append({"object": "paymentservice", "why": PRIVATE})
    _report(raw, report)
    before = deepcopy(raw)
    plan = edit.plan(raw)
    assert plan["references"] == ([3, 2, 1] if reverse else [1, 2, 3])
    assert plan["other_evidence"] == 1 and plan["checked_calls"] == [1, 2, 3]
    fields = [e["field"] for e in plan["edits"]]
    assert fields == [f"root_causes.1.evidence.{i}" for i in ([2, 0] if reorder else [0, 2])]
    candidate = edit.preview(raw, plan)
    expected = deepcopy(report)
    for row in plan["edits"]:
        expected["root_causes"][1]["evidence"][int(row["field"].split(".")[-1])] = row["replacement"]
    assert candidate == expected and candidate != report
    assert edit.restore(raw, candidate) == report
    assert raw == before
    for secret in ("private", PRIVATE, HOME_ID[:8], "2027-02-03", "example.invalid"):
        assert secret not in json.dumps(plan, ensure_ascii=False)


def test_unbound_legacy_example_can_be_reviewed_but_not_edited():
    raw = example()
    assert currency_timing.inspect(raw, trajectory.review(raw))
    assert edit.plan(raw) is None


@pytest.mark.parametrize(
    "extra",
    [
        (MONEY, [currency(1320, LIST)]),
        (MONEY, [currency(250)]),
        (MONEY, [{**currency(1400), "pid": 123}]),
        (FRONT, [http(350, "request complete", True, 180) | {"http.req.id": "other"}]),
        (FRONT, [{**logs()[FRONT][-1], "http.resp.took_ms": 200}]),
        (FRONT, [{**logs()[FRONT][3], "http.resp.status": 500}]),
    ],
)
def test_additional_support_conflict_or_process_change_withholds_both_edits(extra):
    raw = bound([extra])
    assert edit.plan(raw) is None
    assert cli.audit(raw) == {"state": "unchanged"}


@pytest.mark.parametrize("page_index", [0, 1, 2, 3])
@pytest.mark.parametrize("defect", ["echo", "metadata", "arguments", "saved", "images", "id"])
def test_all_relevant_pages_require_their_own_binding_even_outside_cited_three(page_index, defect):
    raw = bound([(FRONT, [logs()[FRONT][-1]])])
    initial = edit.plan(raw)
    assert initial and initial["checked_calls"] == [1, 2, 3, 4]
    call = raw["tool_calls"][page_index]
    reply = next(m for m in raw["messages"] if m.get("tool_call_id") == call["tool_call_id"])
    result = call["result"]
    if defect == "echo":
        reply["content"] = reply["content"].replace("boutique", "other", 1)
    elif defect == "metadata":
        reply["content"] = reply["content"].split(tool_evidence._META, 1)[1]
    elif defect == "arguments":
        del result["params"]
    elif defect == "saved":
        result["data"] += "\n"
    elif defect == "images":
        result["images"] = ["private"]
    else:
        result["tool_call_id"] = "different"
    assert edit.plan(raw) is None
    with pytest.raises(ValueError):
        edit.preview(raw, initial)


@pytest.mark.parametrize("key", ["root_causes", "not_causes"])
def test_same_named_subject_requires_joint_review(key):
    raw = bound()
    report = trajectory.parse_report(raw)
    report[key].append({"object": "boutique/deployment/currencyservice"})
    _report(raw, report)
    assert edit.plan(raw) is None


@pytest.mark.parametrize("change", ["field", "replacement", "call", "turn", "source", "drop", "extra"])
def test_neither_supplied_text_nor_an_earlier_proposal_can_enter_preview(change):
    raw = bound()
    draft = edit.plan(raw)
    if change == "field":
        draft["edits"][0]["field"] = "root_causes.0.mechanism"
    elif change == "replacement":
        draft["edits"][0]["replacement"] = "private unsafe"
    elif change == "call":
        draft["references"][0] = True
    elif change == "turn":
        draft["report_turn"] += 1
    elif change == "source":
        raw["extra"] = "private"
    elif change == "drop":
        draft["edits"].pop()
    else:
        draft["mechanism"] = "network"
    with pytest.raises(ValueError, match="unverified currency citations"):
        edit.preview(raw, draft)


def test_preview_cannot_overwrite_independent_changes_during_restore():
    raw = bound()
    updated = edit.preview(raw, edit.plan(raw))
    updated["root_causes"][0]["mechanism"] = "network"
    with pytest.raises(ValueError, match="unexpected report"):
        edit.restore(raw, updated)
    assert trajectory.parse_report(raw)["root_causes"][0]["mechanism"] == "app"


def test_report_sanitizes_fields_and_rechecks_round_trip(tmp_path, monkeypatch, capsys):
    path = tmp_path / "FL02-r1.json"
    path.write_text(json.dumps(bound()), encoding="utf8")
    before = path.read_bytes()
    monkeypatch.setattr(cli.trajectory_cost, "DEFAULT", tmp_path)
    monkeypatch.setattr(cli.trajectory_cost, "FILES", (path.name,))
    cli.main(["--json"])
    serialized = capsys.readouterr().out
    data = json.loads(serialized)
    assert data["summary"] == {"runs": 1, "states": {"draft": 1}, "citations": 2}
    cli.main([])
    out = capsys.readouterr().out
    assert "同一前端时钟" in out and "跨服务时钟未校准" in out and "根因和机制未改" in out
    for text in (out, serialized):
        for secret in (PRIVATE, HOME_ID[:8], "03:04:", "example.invalid", "private", "digest"):
            assert secret not in text
    assert path.read_bytes() == before


def test_unreadable_final_is_counted_separately():
    raw = bound()
    raw["messages"][-1]["content"] = raw["result"] = raw["result"] + " private"
    assert cli.audit(raw) == {"state": "abstain"}
    assert edit.plan(raw) is None
