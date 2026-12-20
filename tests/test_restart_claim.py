"""Only one direct assertion and one visible table. No live queries, rewrites or labels."""

import json
from copy import deepcopy

import pytest
from test_query_comparison import entry
from test_restart_coverage import page
from test_table_literals import table
from test_tool_coach_query import _prefix
from test_tool_localization_query import _raw

from triage import restart_claim, restart_coverage

WIDE = "所有 Pod restartCount=0"


def draft(text=WIDE, *, other=False):
    report = {
        "root_causes": [{"object": "private-service", "evidence": ["private-note", text] if other else []}],
        "not_causes": [{"object": "private", "why": "private-reason" if other else text}],
    }
    return {"role": "assistant", "content": json.dumps(report, ensure_ascii=False)}


def case(*, text=WIDE, **kwargs):
    raw = _raw([page("private-1 0"), table("other"), table("third")], [table("fourth")])
    raw["messages"][-1]["content"] = raw["result"] = draft(text, **kwargs)["content"]
    return raw


def check(rows, msg):
    before = deepcopy((rows, msg))
    note = restart_claim.review(rows, msg)
    assert (rows, msg) == before
    return note


@pytest.mark.parametrize("other", [True, False])
@pytest.mark.parametrize(
    "text",
    [
        WIDE,
        "已检查，全部 Pod Ready、restartCount 0、其他正常。",
        "Pod 全部 Running/Ready、restartCount=0",
        "1 个 Pod restartCount 全 0，private-reason",
    ],
)
def test_earlier_parallel_table_can_be_cross_checked_without_asserting_a_mistake(text, other):
    rows = case(text=text, other=other)["messages"]
    note = check(rows[:-1], draft(text, other=other))
    assert note == {
        "version": 1,
        "state": "scope_only",
        "turn": 3,
        "field": "root_causes.0.evidence.1" if other else "not_causes.0.why",
        "table": {
            "issued": 1,
            "returned": 3,
            "turn": 1,
            "visible_from": 2,
            "column": 2,
            "rows": 1,
            "scope": "first",
            "nonzero": 0,
            "counters": 1,
        },
    }
    text = restart_claim.describe(note)
    assert "第 1 项" in text and "仅凭此表无法确认" in text and "回包 #3" in text
    assert not any(
        x in text + repr(note) for x in ("private", "restartCount", "metadata.name", "third", "fourth")
    )


@pytest.mark.parametrize(
    "text",
    [
        "15 个 Pod restartCount 全 0",
        "不是" + WIDE,
        "未确认，" + WIDE,
        "无法证明，" + WIDE,
        "仅看首项，" + WIDE,
        WIDE + "？",
        "如果，" + WIDE,
        WIDE + "，不代表全部状态",
        WIDE + "，限本列",
        "按当前投影，" + WIDE,
        WIDE + "，这个说法不准确",
        "所有 Pod" + " " * 10000 + "1",
        "引用，" + WIDE,
        "“" + WIDE + "”",
        WIDE + "，只查了 [0]",
        WIDE + ".5",
        WIDE + "0",
        "private" + WIDE,
        WIDE + "，" + WIDE,
        "所有 Pod Ready",
        "restartCount 全 0",
        "所有 Pod restartCount=0 或 1",
        "所有 Pod restartCount=0，可能有遗漏",
    ],
)
def test_no_ambiguous_quoted_qualified_or_wrong_size_claim(text):
    assert check(_prefix([page("private-1 0")]), draft(text)) is None


@pytest.mark.parametrize(
    "kwargs",
    [
        {"field": "status.phase=Running"},
        {"label": "app=x"},
        {"pattern": "private"},
        {"pattern": "null"},
        {"path": restart_coverage._ALL},
        {"kind": "deployments"},
        {"namespace": "other"},
        {"stderr": "private"},
    ],
)
def test_table_must_verify_unfiltered_first_counter(kwargs):
    assert check(_prefix([page("private-1 0", **kwargs)]), draft()) is None


def test_contradictory_incomplete_or_duplicate_evidence():
    a, b = page("private-1 0"), page("private-1 1")
    for rows in [
        _prefix([b]),
        _prefix([a, b]),
        _prefix([b], [a]),
        _prefix([a, a]),
        _prefix([a], [page("private-1 0,1", path=restart_coverage._ALL)]),
        _prefix([a, table("other")])[:-1],
        _prefix([a], [table("other")])[:-1],
        _prefix([table("other")]),
        [],
    ]:
        assert check(rows, draft()) is None
    for k, v in (("tool_call_id", "foreign"), ("name", "other"), ("content", "0"), ("images", ["private"])):
        rows = _prefix([a])
        rows[-1][k] = v
        assert check(rows, draft()) is None


def test_no_untrusted_report_slots_multiple_targets_or_pending_tools():
    rows = _prefix([page("private-1 0")])
    obj = json.loads(draft()["content"])
    obj["root_causes"][0]["evidence"] = [WIDE]
    assert check(rows, {"role": "assistant", "content": json.dumps(obj)}) is None
    obj["not_causes"][0]["why"] = ""
    obj["root_causes"][0]["evidence"] = []
    obj["private"] = WIDE
    for change in (
        {"content": json.dumps(obj)},
        {"role": "tool"},
        {"content": "invalid"},
        {"tool_calls": [{}]},
    ):
        assert check(rows, draft() | change) is None


@pytest.mark.parametrize("expr", [".status.containerStatuses", ".status | .restartCount", ".metadata.name"])
def test_other_status_query_prevents_a_link(expr):
    rows = _prefix([page("private-1 0")], [entry(expr=expr, rows=1)])
    assert bool(check(rows, draft())) == (expr == ".metadata.name")


@pytest.mark.parametrize(
    "expr", [".status.containerStatuses[*]", ".status.containerStatuses[0]", ".status", ".metadata.name"]
)
@pytest.mark.parametrize("data", ["private-1", "map[name:api restartCount:1]"])
def test_second_table_may_hide_whole_status_in_an_unlabelled_column(expr, data):
    a, b = page("private-1 0"), table(data, expr=expr)
    for rows in (_prefix([a, b]), _prefix([b], [a])):
        assert bool(check(rows, draft())) == (expr == ".metadata.name" and data == "private-1")


@pytest.mark.parametrize(
    "extra", [entry(expr=".metadata.name", rows=1), table("Running", expr=".status.phase")]
)
def test_unrelated_page_must_agree_with_its_request(extra):
    rows = _prefix([page("private-1 0")], [extra])
    assert check(rows, draft())
    rows[-1]["content"] = (
        rows[-1]["content"].replace(".metadata.name", ".status").replace(".status.phase", ".status")
    )
    assert check(rows, draft()) is None
