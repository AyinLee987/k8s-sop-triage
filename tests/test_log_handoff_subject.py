"""No archived object names or answers required."""

import json
from copy import deepcopy

import pytest
from test_log_claim_evidence import _terminal
from test_log_funnel import POD, page
from test_log_handoff_pages import record

from triage import handoff_subject as h
from triage import log_handoff

A = "frontend-abcdefgh-12345"
B = "frontend-abcdefgh-12346"
C = "frontend-abcdefgh-12347"


def _page(pod):
    params, text = page()
    return "success", ({**params, "pod_name": pod}, text.replace(POD, pod))


def _record():
    return record(_page(A), _page(B), _page(A))


def test_positions_preserve_duplicates_and_never_include_a_sibling_for_specific_pods():
    raw = _terminal(
        _record(),
        ["boutique/Deployment/frontend", "boutique/Pod/" + B, "frontend（Pod " + A + "）"],
        [A, "frontend", "frontend", "Pod/" + C, "Pod/frontend"],
    )
    raw["tool_calls"].reverse()
    before = deepcopy(raw)
    note = h.inspect(raw)
    assert raw == before and note["pages"] == log_handoff.inspect(raw)["rows"]
    assert [i["id"] for i in note["claims"]] == [
        *[f"root_causes.{i}" for i in range(3)],
        *[f"not_causes.{i}" for i in range(5)],
    ]
    assert [(i["relation"], i["calls"]) for i in note["claims"]] == [
        ("service", [3, 2, 1]),
        ("pod", [2]),
        ("pod", [3, 1]),
        ("pod", [3, 1]),
        ("service", [3, 2, 1]),
        ("service", [3, 2, 1]),
        ("pod", []),
        ("pod", []),
    ]
    assert [i["mentions_logs"] for i in note["claims"]] == [False] * 3 + [True] * 5
    note["claims"][4]["calls"].clear()
    assert note["claims"][5]["calls"] == [3, 2, 1]
    for value in (A, B, C, "private", "boutique", "metadata", "2026-", "Pod/", "abcdefgh"):
        assert value not in json.dumps(note)


@pytest.mark.parametrize(
    "obj",
    [
        "frontend + shippingservice",
        "frontend（other）",
        "frontend（" + A + "） (" + B + ")",
        "other/Pod/" + B,
        "other/Deployment/frontend",
        "boutique/Deployment/frontend (pod/other/" + B + ")",
        "Frontend",
        "Deployment/" + B,
        "pod/" + A + " (" + B + ")",
        "deployment+pod/frontend",
        "frontend（Pod shippingservice-abcdefgh-12345）",
        "frontend (" + A + "）",
        "frontend (frontend-other)",
        "frontend (" + A + " / " + B + ")",
        "frontend\n",
        "frontend (" + " " * 505 + A + ")",
    ],
)
def test_ambiguous_or_unknown_is_not_broadened_to_all_queries(obj):
    note = h.inspect(_terminal(_record(), [], [obj]))
    assert note["claims"] == [{"id": "not_causes.0", "relation": "held", "calls": [], "mentions_logs": True}]


def test_bounded_qualifiers_and_reason_cannot_supply_a_different_scope():
    raw = _terminal(_record(), ["Deployment+Pod/frontend (boutique/POD/" + A + ")", "shippingservice"], [])
    raw["result"] = raw["messages"][-1]["content"] = raw["result"].replace("private-note", A + " 日志")
    a, b = h.inspect(raw)["claims"]
    assert a["relation"] == "pod" and a["calls"] == [1, 3] and a["mentions_logs"]
    assert b == {
        "id": "root_causes.1",
        "relation": "service",
        "calls": [],
        "service": "shippingservice",
        "mentions_logs": True,
    }


def test_missing_report_is_different_from_an_empty_report():
    raw = _terminal(_record(), [], [])
    note = h.inspect(raw)
    assert note["claims"] == []
    raw["messages"][-1]["content"] = raw["result"] = "unfinished {"
    assert h.inspect(raw) == {"pages": note["pages"], "claims": None}
    raw["num_compactions"] = 1
    assert h.inspect(raw) is None


def test_recompute_after_a_receipt_changes():
    raw = _terminal(_record(), [B], [])
    assert h.inspect(raw)["claims"][0]["calls"] == [2]
    raw["tool_calls"][1]["result"]["data"] += "private"
    note = h.inspect(raw)
    assert note["pages"][1]["state"] == "unverified"
    assert note["claims"][0]["calls"] == []
