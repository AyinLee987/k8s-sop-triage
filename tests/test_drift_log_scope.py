"""Control edits operate only in memory and preserve valid parallel batches."""

from __future__ import annotations

import json
from copy import deepcopy

import pytest
from test_cart_reply_guards import _page, _raw
from test_decision_scope import _scenario
from test_log_funnel import POD

from scripts import drift_log_scope as audit


def _case(why="日志无错误", fenced=False):
    first = _page("private-row", omitted=4)
    second = _page("private-peer")
    raw = _raw(first, second)
    for call in raw["tool_calls"]:
        call["result"]["data"] = "\n" + call["result"]["data"]
    h, r = _scenario(True, first, second)
    user, batch, a, peer, b = h
    batch["tool_calls"] += peer["tool_calls"]
    for i, req in enumerate(batch["tool_calls"]):
        req["index"] = i
    r["not_causes"] = [{"object": "frontend", "why": why}]
    ticks = chr(96) * 3
    body = json.dumps(r, ensure_ascii=False)
    if fenced:
        body = f"Summary\n{ticks}json\n{body}\n{ticks}\n"
    return [user, batch, b, a, {"role": "assistant", "content": body}], list(reversed(raw["tool_calls"]))


@pytest.mark.parametrize("fenced", [True, False])
def test_parallel_identity_and_well_formed_counterfactuals(fenced):
    h, a = _case(fenced=fenced)
    original = deepcopy((h, a))
    c, view = audit.audit(h, a)
    assert (h, a) == original
    assert c["controls"] == 2 and c["matched_pages"] == c["different_slot"] == 1
    (note,) = view["current"]
    page = note["pages"][0]
    assert page["archive"] == 2 and page["issued"] == 1
    assert page["visible_from"] == view["turn"] == 2
    assert not any(s in json.dumps(view, ensure_ascii=False) for s in (POD, "private", "日志无错误"))
    left = audit._without(h[:-1], note["pages"])
    (kept,) = left[1]["tool_calls"]
    assert kept["index"] == 0 and kept["id"] == left[-1]["tool_call_id"]
    variant = audit._limited(h[-1], note["field"], note["span"])
    assert ("Summary" in variant["content"]) == fenced
    assert "未展示部分" in variant["content"]


def test_multi_part_old_warning_not_treated_as_a_verified_single_claim():
    h, a = _case("日志无错误、无 500")
    c, view = audit.audit(h, a)
    assert not view["current"] and c["legacy_pages"] == 1
    assert view["baseline"]["not_causes.0.why"]["also_denies_500"]
    assert not c["controls"]


def test_swapped_archive_cannot_supply_a_different_receipt():
    h, a = _case()
    a[1]["result"]["data"] = a[0]["result"]["data"]
    with pytest.raises(ValueError):
        audit.audit(h, a)
