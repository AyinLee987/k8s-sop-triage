"""An address warning, the request that failed and its observation have different timing."""

import json
from argparse import Namespace
from copy import deepcopy

import pytest
from test_cart_stream import _ARGS
from test_decision_observer import _choose, _inspect, _tools
from test_decision_preview_observer import _model
from test_endpoint_query import ADDRESS, BAD_IP, IP, OK, query
from test_endpoint_retry import BOTH, GUARDED, ITERATE
from test_tool_localization_query import _raw

from scripts import decision_drift as cli
from scripts import drift_stream_replay as stream
from triage import decision_drift as drift
from triage.decision_drift_observer import DriftObserver


def _report(monkeypatch, *batches):
    h = _raw(*batches)["messages"]
    h[3 : 3 + len(batches[0])] = reversed(h[3 : 3 + len(batches[0])])
    monkeypatch.setattr(cli.dispatch_review, "_inputs", lambda _: [("fixture", h)])
    full = cli.collect(Namespace(verify=True, stdin=False))
    row = full["records"][0]
    actor = DriftObserver([], **_ARGS)
    steps = []
    for i, msg in enumerate(h):
        if msg["role"] != "assistant":
            continue
        prefix = h[: i + 1]
        draft = _model(msg)
        _inspect(actor, draft)
        _choose(actor, prefix[:-1], draft, tools=_tools())
        step = drift.pending(prefix, compacted=False)
        assert actor.current == step
        step.update(
            seen_issue=actor.first_issue, seen_with_time=actor.first_with_time, seen_action=actor.first_action
        )
        steps.append((step, actor.first))
    counts = stream.check(steps, row)
    return h, full, row, steps, counts


def test_first_observation_does_not_change_the_recorded_draft(monkeypatch):
    h, full, row, steps, counts = _report(monkeypatch, [query(BOTH, err=BAD_IP)])
    assert counts["address_draft"] == counts["address_exact"] == 1
    assert row["events"] == row["first_issue"] == [] and "first_action" not in row
    draft, reply = row["address_checks"]
    assert draft == {"stage": "draft", "issued": 1, "turn": 1, "access": "nested", "nested_ports": True}
    assert reply == {"stage": "reply", "issued": 1, "turn": 1, "visible_from": 2, "state": "exact"}
    limited = cli.collect(Namespace(verify=True, stdin=False, through_turn=1))
    assert limited["records"][0]["address_checks"] == [draft]
    assert limited["address_scope"]["exact"] == 0 and full["address_scope"]["additional_runs"] == 1
    first = cli.render(limited)
    assert "若查的是" in first and "所属切片" in first and "第 2 轮" not in first
    final = cli.render(full)
    assert "第 2 轮的回包证实第 1 轮" in final and "未定位到" not in final
    assert "补证状态未知" not in final and "端口遍历" not in final
    for text in (first, final, json.dumps(row["address_checks"])):
        assert not any(key in text for key in ("boutique", "private-", "jq_expr", ".items", "Cannot index"))
    bad = deepcopy(row)
    bad["address_checks"][-1]["visible_from"] = 1
    with pytest.raises(ValueError):
        cli._check_steps(h, bad)
    with pytest.raises(ValueError):
        stream.check(steps, bad)


def test_reversed_simultaneous_receipts_and_unchanged_repeat_rule(monkeypatch):
    _, full, row, _, counts = _report(monkeypatch, [query(_FILTERED), query(BOTH, err=BAD_IP)])
    assert counts["address_draft"] == 2
    assert counts["address_exact"] == counts["address_untested_address"] == 1
    assert full["address_scope"]["overlap"] == 0
    assert {p["issued"]: p["state"] for p in row["address_checks"] if p["stage"] == "reply"} == {
        1: "untested_address",
        2: "exact",
    }
    assert "查询结果为空" in cli.render(full)
    _, repeated, current, _, _ = _report(monkeypatch, [query(IP, err=BAD_IP)], [query(IP, err=BAD_IP)])
    assert repeated["address_scope"]["exact"] == 2 and repeated["address_scope"]["overlap"] == 1
    assert repeated["address_scope"]["additional_runs"] == 0
    assert drift.earliest(current)[0]["kind"] == "repeated_address_access"


@pytest.mark.parametrize(
    "item",
    [
        query(IP, err=BAD_IP, version="wrong/v1"),
        query(IP, err=ITERATE),
        query(IP, err=BAD_IP.replace('"ip"', '"id"')),
        query(IP, notes=["warning"]),
    ],
)
def test_no_specific_diagnostic_on_other_or_unverified_reply(item, monkeypatch):
    _, full, row, _, counts = _report(monkeypatch, [item])
    assert len(row["address_checks"]) == counts["address_draft"] == 1
    assert full["address_scope"]["exact"] == full["address_scope"]["untested_address"] == 0


@pytest.mark.parametrize("damage", ["status", "echo", "tool_name", "image"])
def test_corrupt_visible_reply_cannot_confirm_an_earlier_address_warning(damage):
    h = _raw([query(IP, err=BAD_IP)])["messages"]
    msg = next(m for m in h if m["role"] == "tool")
    if damage == "echo":
        msg["content"] = msg["content"].replace("boutique", "unrelated", 1)
    elif damage == "image":
        msg["images"] = ["unexpected"]
    else:
        msg[damage] = "other"
    row = drift.locate(h, compacted=False)
    if row is not None:
        assert [c["stage"] for c in row["address_checks"]] == ["draft"]


def test_correct_read_and_old_endpoints_have_no_warnings(monkeypatch):
    _, full, row, _, _ = _report(
        monkeypatch, [query(ADDRESS, OK), query(IP, err=BAD_IP, kind="endpoints", version="v1")]
    )
    assert "address_scope" not in full and "address_checks" not in row


@pytest.mark.parametrize("selector", ["app=other", "app notin (web)", "app in (other,)", "app<>web"])
def test_conflicting_or_unknown_selector_blocks_even_a_matching_error(selector, monkeypatch):
    from test_decision_ports import _selector

    expr = IP.replace(".items[]", '.items[]|select(.metadata.labels["app"]=="web")')
    item = _selector(query(expr, err=BAD_IP), "label_selector", selector, selector)
    _, full, row, _, _ = _report(monkeypatch, [item])
    assert "address_scope" not in full and "address_checks" not in row


def test_same_path_on_empty_page_and_then_failure_is_only_confirmed_for_the_latter(monkeypatch):
    _, full, row, _, counts = _report(monkeypatch, [query(_FILTERED)], [query(IP, err=BAD_IP)])
    assert counts["address_draft"] == 2
    assert full["address_scope"]["exact"] == full["address_scope"]["untested_address"] == 1
    assert [e["issued"] for e in row["address_checks"] if e.get("state") == "exact"] == [2]
    assert not drift.earliest(row)
    text = cli.render(full)
    assert "第 3 轮的回包证实第 2 轮" in text and "确认第 1 轮" not in text


_FILTERED = IP.replace("|", '|select(.metadata.name=="edge-a")|')


@pytest.mark.parametrize(
    ("expr", "selector", "total", "error", "expected"),
    [
        (IP, "metadata.name=edge-a", 1, BAD_IP, None),
        (IP, "metadata.name=edge-a", 0, BAD_IP, "exact"),
        (IP, "metadata.name!=edge-b", 1, BAD_IP, "exact"),
        (IP, None, 10, None, None),
        (IP, None, 0, None, "untested_address"),
        (_FILTERED, None, 10, None, "untested_address"),
        ("[" + _FILTERED + "]", None, 10, None, None),
        (_FILTERED, "metadata.name=edge-a", 1, None, None),
        (_FILTERED, "metadata.name=edge-a", 0, None, "untested_address"),
    ],
)
def test_counters_must_allow_the_observed_result(monkeypatch, expr, selector, total, error, expected):
    from test_decision_ports import _selector
    from test_dispatch_outcomes import _checked

    item = _selector(query(expr, err=error), "field_selector", selector, selector)
    stored = item["result"]
    data = json.loads(stored["data"])
    data["total_items_processed"] = total
    stored["data"] = json.dumps(data)
    _, _, row, _, _ = _report(monkeypatch, [item])
    states = [c["state"] for c in row["address_checks"] if c["stage"] == "reply"]
    assert states == ([expected] if expected else [])
    outcome = _checked(item)["static_outcome"]
    if expected:
        assert outcome == expected
    else:
        assert outcome not in {"exact", "untested_address"}


@pytest.mark.parametrize("ports", [".ports", "[.ports[]?|.port]", "[.ports[]|.port]"])
def test_repeated_address_is_visible_before_dispatch_even_with_another_field_risk(ports):
    from triage import drift_repair

    mixed = BOTH.replace("p:.ports", "p:" + ports)
    h = _raw([query(BOTH, err=BAD_IP), query(IP, err=BAD_IP)], [query(mixed, err=BAD_IP)])["messages"]
    h[3:5] = reversed(h[3:5])
    end = max(i for i, m in enumerate(h) if m.get("tool_calls"))
    prefix = h[: end + 1]
    step = drift.pending(prefix, compacted=False)
    expected = {
        "turn": 2,
        "issued": 3,
        "prior": [1, 2],
        "kind": "repeated_address_access",
        "verified_from": 2,
        "verified_by": "draft",
    }
    assert [v for v in drift.verified_actions(step) if v["turn"] == 2] == [expected]
    view = drift_repair.inspect(prefix, compacted=False)
    assert view["state"] == "ready" and not view["previews"]
    assert view["actions"][0]["check"] == "review"
    report = drift.locate(h, compacted=False)
    assert drift.verified_actions(report)[-1] == expected
    assert [v["issued"] for v in drift.first_verified(report)] == [1, 2]
    assert len(drift.verified_actions(report)) == 3


@pytest.mark.parametrize(
    "controls",
    [
        [[query(GUARDED, err=ITERATE)]],
        [[query(IP, err=BAD_IP), query(GUARDED, err=ITERATE)]],
        [[query(IP, err=BAD_IP), query(BOTH)]],
        [[query(IP, err=BAD_IP)], [query(BOTH)]],
        [[query(IP, err=BAD_IP)], [query(".items[]|.metadata.name")]],
        [[query(BOTH, err=BAD_IP, version="wrong/v1")]],
        [[query(_FILTERED, err=BAD_IP)]],
    ],
)
def test_wrong_or_mixed_error_evidence_cannot_justify_an_address_repeat(controls):
    mixed = BOTH.replace("p:.ports", "p:[.ports[]|.port]")
    h = _raw(*controls, [query(mixed, err=BAD_IP)])["messages"]
    end = max(i for i, m in enumerate(h) if m.get("tool_calls"))
    step = drift.pending(h[: end + 1], compacted=False)
    assert step
    assert not [v for v in drift.verified_actions(step) if v["turn"] == step["turn"]]
    assert drift.verified_actions(drift.locate(h, compacted=False))[-1]["verified_by"] == "reply"
