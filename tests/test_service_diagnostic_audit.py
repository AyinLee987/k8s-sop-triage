"""A synthetic learning-style request echo can omit only optional null selectors."""

import json
from collections import Counter
from copy import deepcopy

import pytest
from test_selector_dispatch_audit import BAD_IP, FIRST, _call, _raw

from scripts import service_diagnostic_audit as audit


def _record(nullable):
    raw = _raw([_call(FIRST, error=BAD_IP)])
    if nullable:
        fn = raw["messages"][2]["tool_calls"][0]["function"]
        args = json.loads(fn["arguments"])
        fn["arguments"] = json.dumps({**args, "field_selector": None, "label_selector": None})
    return raw


def _measure(raw):
    counts, diffs = Counter(), Counter()
    sides = {"original": Counter(), "compact": Counter()}
    audit._profile(raw, counts, sides, diffs)
    return counts, sides, diffs


@pytest.mark.parametrize("nullable", [False, True])
def test_unchanged_receipts_identical_position_and_no_query_export(nullable):
    raw = _record(nullable)
    before = deepcopy(raw)
    counts, sides, diffs = _measure(raw)
    assert counts["already_omitted"] == int(not nullable)
    assert counts["calls"] == counts["queries"] == counts["batches"] == 1
    assert counts["two_omitted"] == int(nullable)
    assert (
        sides["original"]
        == sides["compact"]
        == dict.fromkeys(["localized", "endpoint", "proposals", "paired", "advice"], 1)
    )
    assert not any(diffs.values()) and raw == before
    assert not any(
        v in json.dumps((counts, sides, diffs))
        for v in (".items", "namespace", "jq_expr", "boutique", "tool_call_id")
    )


def test_full_echo_cannot_be_rewritten_to_manufacture_comparability():
    raw = _raw([_call(FIRST, (), BAD_IP)])
    before = deepcopy(raw)
    with pytest.raises(ValueError):
        _measure(raw)
    assert raw == before


def test_equal_counts_with_different_coordinates_still_fail_the_comparison(monkeypatch):
    real = audit._trace
    events = []

    def changed(history):
        result = real(history)
        if events:
            result["paired"][0]["issued"] += 1
        events.append(result)
        return result

    monkeypatch.setattr(audit, "_trace", changed)
    _, sides, diffs = _measure(_record(True))
    assert sides["original"] == sides["compact"]
    assert diffs["paired"] == sum(diffs.values()) == 1
