"""Synthetic metric tables. The tests need no saved agent responses."""

import json

import pytest

from scripts import interface_tables as audit
from triage import tool_evidence as evidence
from triage.boutique import SERVICES


def body(drop="0/0", error="0/0", packets="1/2"):
    rows = [
        f"| {name}-abcdef1234-abcde | - | - | - | - | - | - | {packets} | "
        f"{drop if i == 0 else '0/0'} | {error if i == 0 else '0/0'} |"
        for i, name in enumerate(sorted(SERVICES))
    ]
    note = "说明：窗口 = 最近约 21 秒。启动以来从容器启动算起。" + audit.NOTE
    return "\n".join([audit.TITLE, "", audit.HEADER, audit.RULE, *rows, note])


def history():
    args = json.dumps({"window_seconds": 15})
    call = {"id": "key", "function": {"name": audit.TOOL, "arguments": args}}
    meta = json.dumps({"tool_name": audit.TOOL, "tool_call_id": "key"})
    reply = {
        "role": "tool",
        "tool_call_id": "key",
        "name": audit.TOOL,
        "content": evidence._ECHO
        + args
        + evidence._END
        + evidence._META
        + meta
        + "\n"
        + body(),
    }
    return [{"role": "assistant", "tool_calls": [call]}, reply]


def test_linked_observation_separates_requested_and_reported_window():
    (page,) = audit.observations(history())
    assert page == {
        "turn": 1,
        "visible_from": 2,
        "issued": 1,
        "window_s": 21,
        "requested_s": 15,
        "footnote": True,
        "objects": 15,
        "zero_rows": 15,
        "missing_rows": 0,
        "nonzero_rows": 0,
        "all_zero": True,
    }
    assert audit.table(body(packets="-/-"))["all_zero"]


@pytest.mark.parametrize(
    "fault", ["header", "short", "duplicate", "shift", "scope", "time", "malformed"]
)
def test_refuse_incomplete_or_ambiguous_table(fault):
    lines = body().splitlines()
    if fault == "header":
        lines[2] = lines[2].replace("收丢包", "发丢包")
    elif fault == "short":
        del lines[4]
    elif fault == "duplicate":
        lines[4] = lines[5]
    elif fault == "shift":
        lines[4] = lines[4].replace("| - ", "", 1)
    elif fault == "scope":
        lines[-1] = lines[-1].replace("eth0", "eth1")
    elif fault == "time":
        lines[-1] = lines[-1].replace("21 秒", "0 秒")
    else:
        lines[4] = lines[4].replace("0/0", "n/a")
    with pytest.raises(ValueError):
        audit.table("\n".join(lines))


@pytest.mark.parametrize("column", ["drop", "error"])
@pytest.mark.parametrize("value", ["-/0", "0/-", "-/-", "0/3", "1/0", "1/-"])
def test_one_missing_or_nonzero_direction_invalidates_all_zero(column, value):
    page = audit.table(body(**{column: value}))
    assert not page["all_zero"] and page["zero_rows"] == 14
    assert page["missing_rows"] == int("-" in value)
    assert page["nonzero_rows"] == int("1" in value or "3" in value)


def test_missing_or_mislinked_response():
    h = history()
    with pytest.raises(ValueError):
        audit.observations(h[:1])
    h[1]["content"] = h[1]["content"].replace("key", "other")
    with pytest.raises(ValueError):
        audit.observations(h)


def test_cohort_and_redaction(monkeypatch):
    cases = [(str(i), history(), []) for i in range(24)]
    second = history()
    second[0]["tool_calls"][0]["id"] = second[1]["tool_call_id"] = "next"
    second[1]["content"] = second[1]["content"].replace("key", "next")
    for _, h, _ in cases[:12]:
        h.extend(second)
    monkeypatch.setattr(audit.redecision, "histories", lambda: cases)
    result = audit.audit()
    assert result["windows_s"] == {21: 36}
    assert result["objects"] == 540 and result["zero_pages"] == 36
    assert "abcdef" not in json.dumps(result)
    cases.pop()
    with pytest.raises(ValueError):
        audit.audit()
