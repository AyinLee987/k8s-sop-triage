"""Reject invalid conclusions without publishing payloads or inventing tool counts."""

from __future__ import annotations

import json

import pytest
from test_alert_receiver import ANSWER, Clock, alert, ar, receiver

_SECRET = "private-test-sentinel"
_REJECTED = "HolmesGPT: invalid final diagnosis"


def _deliver(tmp_path, response):
    hits = []
    clock = Clock()

    def chat(*_):
        hits.append(1)
        return response

    rec = receiver(tmp_path, clock, chat)
    payload = {"alerts": [alert()]}
    action, name = rec.handle(payload, inline=True)
    assert action == "start"
    folder = tmp_path / name
    local = json.loads((folder / "incident.json").read_bytes())
    report = (folder / "report.md").read_text(encoding="utf8")
    assert not rec.gate.running and rec.gate.today == 1
    original = rec.events_since()
    restored = receiver(tmp_path, clock, chat)
    assert restored.events_since() == original and restored.gate.today == 1
    assert restored.handle(payload, inline=True)[0] == "skip"
    assert hits == [1]
    assert not any({"diagnosis_rejection", "tool_calls_provided"}.intersection(event) for event in original)
    return local, report, original[-1]


@pytest.mark.parametrize(
    "text,reason",
    [
        (ANSWER + '\n```json\n{"root_causes": [\n```', "malformed"),
        (ANSWER + "\n```json\n{", "malformed"),
        ('{"root_causes":[],"root_causes":[]}', "malformed"),
        (ANSWER + "\n" + _SECRET, "nonfinal"),
        (ANSWER + "\n</｜｜DSML｜｜ calls>", "nonfinal"),
        ('{"error":"private-test-sentinel","root_causes":[]}', "reported_error"),
        ('{"exit":1,"root_causes":[]}', "reported_error"),
        ('{"error":0,"root_causes":[]}', "reported_error"),
        ('{"exit":false,"root_causes":[]}', "reported_error"),
        ('{"finish_reason":"length","root_causes":[]}', "incomplete_answer"),
    ],
)
def test_rejection_detail_only_in_local_record_and_report(tmp_path, capsys, text, reason):
    text = text.replace("查到了。", _SECRET)
    response = {
        "analysis": text,
        "tool_calls": [{"tool_name": _SECRET}],
        "conversation_history": [{"role": "assistant", "content": text}],
        "diagnosis_rejection": _SECRET,
        "tool_calls_provided": True,
        "metadata": {"costs": {"total_tokens": 37}, "detail": _SECRET},
    }
    local, report, finish = _deliver(tmp_path, response)
    assert local["diagnosis_rejection"] == reason
    assert local["error"] == finish["error"] == _REJECTED
    assert finish["usage"] == local["usage"] and local["usage"]["total_tokens"] == 37
    assert finish["root_causes"] == []
    assert not {
        "analysis",
        "tool_calls",
        "answer",
        "conversation_history",
        "metadata",
        "tool_calls_provided",
    }.intersection(local)
    assert ar._REJECTIONS[reason] in report and "本次未发布根因" in report
    assert "工具调用次数未知" in report and "工具调用 0 次" not in report and "## 结论" not in report
    assert _SECRET not in str((local, report, finish, capsys.readouterr()))
    assert _SECRET not in (tmp_path / "events.jsonl").read_text(encoding="utf8")
    assert reason not in str(finish)


@pytest.mark.parametrize(
    "prior",
    [
        {"finish_reason": "length"},
        {"error": _SECRET},
        {"messages": [{"role": "assistant", "content": _SECRET}]},
        {"metadata": {"costs": {"total_tokens": -1}}},
        {"tool_calls": [False]},
        {"analysis": '{"root_causes":[42]}'},
        {"analysis": '{"root_causes":[],"unexplained":42}'},
        {"analysis": ""},
    ],
)
def test_prior_failure_cannot_acquire_a_diagnosis_label_from_payload(tmp_path, prior):
    local, report, finish = _deliver(
        tmp_path,
        {
            "analysis": ANSWER + "\nextra",
            "diagnosis_rejection": "nonfinal",
            "tool_calls_provided": True,
            **prior,
        },
    )
    assert local["error"] == finish["error"] != _REJECTED
    assert not {"diagnosis_rejection", "tool_calls_provided"}.intersection(local)
    assert _SECRET not in str((local, report, finish)) and "本次未发布根因" not in report
    assert "工具调用次数未知" in report


@pytest.mark.parametrize(
    "fields,known,description",
    [
        ({}, False, "未提供独立工具清单，调用次数未知"),
        ({"tool_calls": None}, False, "未提供独立工具清单，调用次数未知"),
        ({"tool_calls": []}, True, "独立工具清单有 0 条记录"),
        ({"tool_calls": [{"result": {"error": "query failed"}}]}, True, "独立工具清单有 1 条记录"),
    ],
)
@pytest.mark.parametrize("text", [ANSWER, "旧版文字交接"])
def test_provided_is_distinct_from_empty_and_counts_only_records(tmp_path, fields, known, description, text):
    local, report, finish = _deliver(
        tmp_path,
        {
            "analysis": text,
            "tool_calls_provided": not known,
            "diagnosis_rejection": "reported_error",
            **fields,
        },
    )
    assert local["tool_calls_provided"] is known and local["tool_calls"] == (fields.get("tool_calls") or [])
    assert local["analysis"] == text and not finish["error"]
    assert description in report and "diagnosis_rejection" not in local
    assert bool(local["answer"]) == (text == ANSWER)
    assert ("## 结论" in report) == (text == ANSWER)


@pytest.mark.parametrize("forged", [_SECRET, {}, None, ["nonfinal"]])
def test_legacy_ambiguous_empty_list_and_untrusted_reason(forged):
    record = {
        "incident": "example",
        "cluster": "lab",
        "namespace": "boutique",
        "alerts": [],
        "error": _REJECTED,
        "tool_calls": [],
        "diagnosis_rejection": forged,
    }
    report = ar.render_report(record)
    assert "工具调用次数未知" in report and _SECRET not in report and "本次未发布根因" not in report
    assert "独立工具清单有 1 条记录" in ar.render_report({**record, "tool_calls": [{}]})


@pytest.mark.parametrize(
    "fields,label", [({}, "未提供独立工具清单"), ({"tool_calls": []}, "独立工具清单有 0 条记录")]
)
def test_count_of_separate_records_cannot_rule_out_a_tool_in_the_conversation(tmp_path, fields, label):
    history = [
        {
            "role": "assistant",
            "tool_calls": [
                {"id": "one", "type": "function", "function": {"name": "lookup", "arguments": "{}"}}
            ],
        },
        {"role": "tool", "name": "lookup", "tool_call_id": "one", "content": "result"},
        {"role": "assistant", "content": ANSWER},
    ]
    record, report, finish = _deliver(
        tmp_path, {"analysis": ANSWER, "conversation_history": history, **fields}
    )
    assert not finish["error"] and record["conversation_history"] == history
    assert label in report and "工具调用 0 次" not in report
