"""Replay the fixed printer matrix without a shell, cluster or saved investigations."""

import json
import re
from collections import Counter, defaultdict
from copy import deepcopy
from dataclasses import replace
from pathlib import Path

import pytest
from test_table_column_controls import _reply

from scripts import table_column_controls as controls
from triage import table_dispatch

_PRINTER = Path(__file__).resolve().parents[1] / "experiments/tableprinter/printer.json"
_EXPECTED = {
    "preview": 4,
    "verify": 16,
    "already_fixed": 20,
    "filtered": {"gained": 2, "lost": 4, "switched": 4, "unchanged": 6},
}


def _filtered(folder, template, item, *, pattern=None):
    reply = _reply(item)
    if pattern:
        reply["rows"] = [line for line in reply["rows"] if re.search(pattern, line)]
        reply["count"] = len(reply["rows"])
    return reply


def _run(**options):
    items = controls._load(_PRINTER)
    original = deepcopy(items)
    result = controls._matrix(_PRINTER.parent, "synthetic", items, **options)
    assert items == original
    return result


def test_dispatch_checks_are_opt_in_and_keep_the_original_report(monkeypatch):
    replies = defaultdict(dict)
    decisions = Counter()
    plan = table_dispatch.plan

    def reply(folder, template, item, *, pattern=None):
        body = _filtered(folder, template, item, pattern=pattern)
        group = replies[item["case"], pattern]
        assert item["variant"] not in group
        group[item["variant"]] = [line.split()[0] for line in body["rows"]]
        return body

    def observe(messages):
        assert [m["role"] for m in messages] == ["system", "user", "assistant", "tool", "assistant"]
        prior, error, pending = messages[-3:]
        (first,) = prior["tool_calls"]
        (second,) = pending["tool_calls"]
        assert error["tool_call_id"] == first["id"] != second["id"]
        assert "invalid array index" in error["content"]
        assert not pending.get("content")
        original, current = [json.loads(req["function"]["arguments"]) for req in (first, second)]
        assert original["filter_pattern"] == current["filter_pattern"]
        decisions[current["kind"], current["filter_pattern"], current["columns"]] += 1
        return plan(messages)

    monkeypatch.setattr(controls, "_reply", reply)
    monkeypatch.setattr(table_dispatch, "plan", observe)
    baseline = _run()
    assert not decisions and "dispatch" not in baseline and len(replies) == 4
    replies.clear()
    result = _run(check_dispatch=True)
    assert result.pop("dispatch") == _EXPECTED
    assert result == baseline
    assert len(replies) == 20
    assert Counter(case for case, _ in replies) == Counter({case: 5 for case in baseline["cases"]})
    expected = Counter()
    outcomes = Counter()
    items = controls._load(_PRINTER)
    for (case, pattern), group in replies.items():
        assert group.keys() == {"original", "dropped", "repaired"}
        for item in items:
            if item["case"] == case and item["variant"] != "original":
                expected[item["kind"], pattern, item["columns"]] += 1
        if pattern:
            left, right = group["dropped"], group["repaired"]
            if len(left) == len(right):
                outcomes["unchanged" if left == right else "switched"] += 1
            else:
                outcomes["gained" if len(left) < len(right) else "lost"] += 1
    assert decisions == expected
    assert outcomes == _EXPECTED["filtered"]


@pytest.mark.parametrize("damage", ["other_object", "wrong_value", "boolean_count", "changed_scope", "stderr"])
def test_a_filtered_reply_must_match_the_exact_expected_row_and_envelope(monkeypatch, damage):
    changed = []

    def reply(folder, template, item, *, pattern=None):
        body = _filtered(folder, template, item, pattern=pattern)
        if not pattern or item["variant"] != "repaired" or body["count"] != 1 or changed:
            return body
        changed.append(True)
        if damage == "other_object":
            (other,) = set(_reply(item)["rows"]) - set(body["rows"])
            body["rows"] = [other]
        elif damage == "wrong_value":
            body["rows"] = [body["rows"][0] + "-changed"]
        elif damage == "boolean_count":
            body["count"] = True
        elif damage == "changed_scope":
            body["scope"]["namespace"] = "other"
        else:
            body["stderr"] = "unexpected warning"
        return body

    monkeypatch.setattr(controls, "_reply", reply)
    with pytest.raises(ValueError):
        _run(check_dispatch=True)
    assert changed


@pytest.mark.parametrize(
    "damage", ["missing", "wrong_field", "filtered_draft", "wrong_action", "already_fixed"]
)
def test_correct_printer_results_cannot_mask_an_incorrect_dispatch_decision(monkeypatch, damage):
    plan = table_dispatch.plan
    changed = []

    def bad_plan(messages):
        drafts = plan(messages)
        if not drafts:
            if damage == "already_fixed":
                changed.append(True)
                return (controls.table_columns.Proposal({}),)
            return drafts
        (draft,) = drafts
        if damage == "missing":
            changed.append(True)
            return ()
        if damage == "wrong_field" and draft.params is not None:
            changed.append(True)
            return (replace(draft, params={**draft.params, "columns": "NAME:.metadata.name"}),)
        if draft.summary["text_filter"]:
            if damage == "filtered_draft":
                changed.append(True)
                return (replace(draft, params={"columns": "NAME:.metadata.name"}),)
            if damage == "wrong_action":
                changed.append(True)
                return (replace(draft, summary={**draft.summary, "action": "preview"}),)
        return drafts

    monkeypatch.setattr(controls, "_reply", _filtered)
    monkeypatch.setattr(table_dispatch, "plan", bad_plan)
    with pytest.raises(ValueError):
        _run(check_dispatch=True)
    assert changed
