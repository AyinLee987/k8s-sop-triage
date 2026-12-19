"""A later reply can substantiate an earlier call or add one tied action, never backdate evidence."""

import json
from copy import deepcopy
from pathlib import Path

import pytest
from test_cart_stream import _ARGS
from test_decision_observer import _choose, _inspect, _tools
from test_decision_ports import GUARDED, PARTIAL, _failure, _selector
from test_decision_preview_observer import _model
from test_decision_scope import _scenario
from test_decision_series import EXACT, _pending, root
from test_drift_example import _demo
from test_drift_selectors import _bad
from test_endpoint_query import BAD_IP, IP, query
from test_tool_followup_log import example
from test_tool_localization_query import _raw

from scripts import decision_drift as cli
from scripts import drift_stream_replay as replay
from triage import decision_drift as drift
from triage.decision_drift_observer import DriftObserver


def _example():
    return json.loads((Path(__file__).resolve().parents[1] / "examples/drift-first.json").read_bytes())


def _snapshots(history):
    before = deepcopy(history)
    first = next(i for i, item in enumerate(history) if item["role"] == "assistant")
    actor = DriftObserver(history[:first], **_ARGS)
    steps = []
    snapshots = []
    for i, m in enumerate(history):
        if m["role"] != "assistant":
            continue
        draft = _model(m)
        _inspect(actor, draft)
        assert actor.first_verified == []
        _choose(actor, history[:i], draft, tools=_tools())
        result = actor.first_verified
        assert actor.current is not None
        assert result == drift.first_verified(drift.locate(history[: i + 1], compacted=False))
        steps.append(
            (
                {
                    **actor.current,
                    "seen_issue": actor.first_issue,
                    "seen_action": actor.first_action,
                    "seen_with_time": actor.first_with_time,
                    "seen_verified": result,
                },
                actor.first,
            )
        )
        snapshots.append(result)
        if result:
            copy = actor.first_verified
            copy[0]["kind"] = "mutated"
            assert actor.first_verified == result
    report = drift.locate(history, compacted=False)
    replay.check(steps, report)
    cli._check_steps(history, report)
    assert history == before
    return report, snapshots, steps


def test_late_tie_is_added_to_the_original_batch_in_issue_order(tmp_path):
    data = _example()
    h = data["messages"]
    report, (first, both), steps = _snapshots(h)
    assert [e["issued"] for e in drift.earliest(report)] == [2]
    assert [e["issued"] for e in first] == [2] and both[1:] == first
    assert [(e["turn"], e["issued"], e["verified_from"], e["verified_by"]) for e in both] == [
        (1, 1, 2, "reply"),
        (1, 2, 1, "draft"),
    ]
    steps[0][0]["seen_verified"] = both
    with pytest.raises(ValueError):
        replay.check(steps, report)
    for t, expected in [(1, first), (2, both)]:
        args = ["--first-verified", "--through-turn", str(t)]
        compact = json.loads(_demo(tmp_path, *args, "--json", data=data))
        assert compact["verified_actions"] == len(expected)
        assert compact["located"] == 1 and compact["records"][0]["first_verified"] == expected
        text = _demo(tmp_path, *args, data=data)
        assert ("第 1 轮发出 #1，第 2 轮选择前已能从回包核实。" in text) == (t == 2)
        assert "第 2 轮收到回包" not in text
        assert ("#1" in text) == (t == 2)
        assert "#2" in text and "第 2 列的标签键" in text
        assert not any(token in text for token in ("Cannot index", "edge-a", "service-name"))


@pytest.mark.parametrize("index", [0, 1])
def test_verified_stream_cannot_silently_drop_a_snapshot(index):
    report, _, steps = _snapshots(_example()["messages"])
    del steps[index][0]["seen_verified"]
    with pytest.raises(ValueError):
        replay.check(steps, report)


def test_old_action_and_current_mistake_known_on_same_turn():
    h = _raw([query(IP, err=BAD_IP)], [_bad()])["messages"]
    report, (before, seen, last), _ = _snapshots(h)
    assert not before and seen == last and [e["issued"] for e in seen] == [1]
    assert [e["issued"] for e in drift.verified_actions(report)] == [1, 2]
    assert drift.earliest(report)[0]["issued"] == 2


def test_repeat_does_not_duplicate_an_earlier_draft_when_receipt_arrives():
    h = _raw([query(IP, err=BAD_IP)], [query(IP, err=BAD_IP)])["messages"]
    report, _, _ = _snapshots(h)
    first, second = drift.verified_actions(report)
    assert first["verified_by"] == "reply" and second["verified_by"] == "draft"
    assert first["verified_from"] == second["verified_from"] == 2 and second["issued"] == 2


@pytest.mark.parametrize(
    ("predicate", "valid"),
    [
        ('.metadata.name==""', False),
        ('.metadata.name=="Edge"', False),
        ('.metadata.name=="edge..x"', False),
        ('.metadata.name=="a-"', False),
        ('.metadata.name=="' + "a" * 254 + '"', False),
        ('.metadata.name=="' + "a" * 253 + '"', True),
        ('.metadata.name=="" or .metadata.name=="a-1.zone"', True),
        ('.metadata.name=="" or .metadata.labels["app"]==""', True),
        ('.metadata.name=="" or .metadata.name=="X"', False),
    ],
)
def test_only_possible_name_branches_can_explain_address_or_port_errors(predicate, valid):
    def filtered(expr):
        return expr.replace(".items[]", f".items[]|select({predicate})")

    calls = [query(filtered(IP), err=BAD_IP), _failure(filtered(GUARDED))]
    history = _raw([deepcopy(calls[0])], calls)["messages"]
    report, _, _ = _snapshots(history)
    actual = [(item["issued"], item["kind"]) for item in drift.verified_actions(report)]
    assert actual == (
        [(1, "address_index"), (2, "repeated_address_access"), (3, "nested_port_iteration")]
        if valid
        else []
    )


def test_excluded_name_cannot_be_rescued_by_an_impossible_name():
    expr = IP.replace(".items[]", '.items[]|select(.metadata.name=="" or .metadata.name=="edge")')
    selector = "metadata.name!=edge"
    bad = _selector(query(expr, err=BAD_IP), "field_selector", selector, selector)
    report, _, _ = _snapshots(_raw([bad])["messages"])
    assert drift.verified_actions(report) == []


@pytest.mark.parametrize(
    "line",
    [
        "157ms 指的是用户侧耗时，与该段无关。",
        "这组数据仅选了最慢的几笔，157ms 按全部订单计算。",
        "157ms 是误写，已撤回。",
    ],
)
def test_qualifying_evidence_must_block_a_verified_median_conflict(line):
    entry = root(cause="延迟 138–224ms", explains=EXACT)
    entry["evidence"].append(line)
    messages = example()["messages"][:-1] + [_pending(entry)]
    report = drift.locate(messages, compacted=False)
    assert report and not any(item["kind"] == "median_conflict" for item in drift.verified_actions(report))


def test_only_unique_port_failure_with_coherent_page_counts():
    h = _raw([_failure(PARTIAL)], [_failure(GUARDED)])["messages"]
    report, (first, second, third), _ = _snapshots(h)
    assert first == second == [] and drift.first_verified(report) == third
    assert third == [
        {"kind": "nested_port_iteration", "turn": 2, "issued": 2, "verified_from": 3, "verified_by": "reply"}
    ]
    bad = _selector(_failure(GUARDED), "field_selector", "metadata.name=one", "metadata.name=one")
    data = json.loads(bad["result"]["data"])
    bad["result"]["data"] = json.dumps({**data, "total_items_processed": 1})
    assert not drift.first_verified(drift.locate(_raw([bad])["messages"], compacted=False))


def test_scope_review_is_not_an_error_and_median_evidence_survives():
    h, answer = _scenario(True)
    review = drift.locate(h + [{"role": "assistant", "content": json.dumps(answer)}], compacted=False)
    assert drift.earliest(review)[0]["kind"] == "scope_conflict" and not drift.first_verified(review)
    m = example()["messages"][:-1] + [_pending(root(explains=EXACT))]
    report = drift.locate(m, compacted=False)
    (median,) = [r for r in drift.verified_actions(report) if r["kind"] == "median_conflict"]
    assert median["issued"] is None and median["basis"] == report["events"][0]["basis"]
    assert median["verified_by"] == "draft" and median["verified_from"] == 3


def test_archive_lookup_does_not_change_ordinal_or_leak_into_ordinary_records():
    data = _example()
    report = drift.locate(data["messages"], compacted=False)
    full = {"records": [{"run": "demo", "archive_by_issued": [2, 1], **report}], "checked_prefixes": True}
    original = deepcopy(full)
    compact = cli._compact_verified(full)
    assert [r["archive"] for r in compact["records"][0]["first_verified"]] == [2, 1]
    assert "#1（归档 #2）" in cli._render_verified(compact, full)
    assert full == original


def test_unverified_risk_without_a_reply_has_no_first_entry(tmp_path):
    data = _example()
    data["messages"] = data["messages"][:2]
    data["messages"][-1]["tool_calls"].pop()
    text = _demo(tmp_path, "--first-verified", data=data)
    report = json.loads(_demo(tmp_path, "--first-verified", "--json", data=data))
    assert "没有足够证据定位" in text and "#1" not in text
    assert report["records"][0]["first_verified"] == [] and report["verified_actions"] == 0


def test_invalid_observer_boundary_clears_the_display():
    h = _raw([_bad()])["messages"]
    actor = DriftObserver([], **_ARGS)
    i = next(i for i, m in enumerate(h) if m["role"] == "assistant")
    first = _model(h[i])
    _inspect(actor, first)
    _choose(actor, h[:i], first, tools=_tools())
    assert actor.first_verified
    last = _model(h[-1])
    _inspect(actor, last)
    _choose(actor, h[:-1], last, tools=_tools(), compacted=True)
    assert not actor.active and not actor.first_verified and actor.current is None
