"""Counterfactual reports on same-summary polls. No historical data or model calls."""

import json
from copy import deepcopy
from itertools import combinations_with_replacement
from math import inf, nextafter

import pytest
from test_route_snapshot import done, poll

from scripts import route_claim_repro as experiment
from scripts import trajectory_draft, trajectory_review
from triage import (
    checkout_cross,
    route_prompt,
    route_review,
    route_snapshot,
    trajectory,
    wording,
)
from triage.reviewer import digest

ONLY = experiment.CLAIMS["only_checkout"].format(op="≥")
EVERY = experiment.CLAIMS["all_checkout_slow"].format(op="≥")


def case(statement=ONLY, orders=(100, 250, 300), other=(50, 70, 200)):
    orders = [done(i, "POST /cart/checkout", ms) for i, ms in enumerate(orders)]
    carts = [done(i + len(orders), "GET /cart", ms) for i, ms in enumerate(other)]
    args = poll(*orders, *carts)
    args[0]["seconds"] = 45.0
    snapshot = route_snapshot.capture(*args)
    raw = experiment._record(args[0], snapshot, statement)
    return raw, checkout_cross.count(args[1])


def view(raw, matrix=None):
    trace = trajectory.review(raw)
    assert trace["state"] in ("review", "no_flags")
    public = route_review.inspect(raw, trace)
    cross = checkout_cross.inspect(raw, trace, matrix) if matrix else None
    draft = wording.plan(raw, trace, None, None, cross, matrix=matrix)
    proposal = wording.preview(raw, draft, matrix=matrix)
    return public, draft, proposal


def update(raw, text):
    raw["messages"][-1]["content"] = raw["result"] = text


@pytest.mark.parametrize("statement", [ONLY, EVERY])
def test_same_baseline_and_question_support_opposite_judgments(statement):
    raw, private = case(statement)
    other, _ = case(statement, (200, 250, 300), (50, 70, 100))
    assert raw["before"] == other["before"] and raw["result"] == other["result"]
    assert raw["tool_calls"] == other["tool_calls"] and raw["messages"][1:] == other["messages"][1:]
    saved = deepcopy(raw)
    public, draft, preview = view(raw)
    assert view(raw, private) == (public, draft, preview)
    assert public["visible_from"] == 1 and public["report_turn"] == 2
    (row,) = public["checks"]
    assert row["decision"] == "no" and row["exceptions"] == [1, 1]
    (edit,) = draft["edits"]
    assert edit["basis"] == "prompt.routes" and "matrix_digest" not in edit
    assert "第一轮" in wording.markdown(draft)
    (field,) = preview["fields"]
    assert field["before"] == statement and "本次路由表" in field["after"] and "耗时" in field["after"]
    assert raw == saved
    opposite, draft, preview = view(other)
    assert opposite["checks"][0]["decision"] == "yes" and not draft and not preview


def test_withheld_unshown_and_stale_tables_do_not_authorize_an_edit():
    raw, _ = case()
    stats = raw["before"]
    assert not route_prompt.exposed(raw, stats | {"seconds": 60.0})
    for key in ("route_counts", "route_count_mode", "before", "prompt", "messages"):
        data = deepcopy(raw)
        data.pop(key)
        assert not route_prompt.exposed(data, stats)
    draft = view(raw)[1]
    draft["edits"][0]["basis"] = "sample.matrix"
    with pytest.raises(ValueError, match="does not match"):
        wording.preview(raw, draft)


@pytest.mark.parametrize("side", ["messages", "conversation_history"])
@pytest.mark.parametrize("change", ["update", "extra_row", "split", "retract"])
def test_later_user_corrections_and_questions_split_across_messages_cannot_authorize_edits(side, change):
    raw, matrix = case()
    history = deepcopy(raw["messages"])
    raw[side] = history
    if change == "update":
        new, _ = case(ONLY, (200, 250, 300), (50, 70, 100))
        history.insert(-1, {"role": "user", "content": "更正，以下为准。\n" + new["prompt"]})
    elif change == "split":
        head, body = raw["prompt"].split("\n\n" + route_prompt.HEADER)
        history[0]["content"] = head
        history.insert(1, {"role": "user", "content": "\n" + route_prompt.HEADER + body})
    elif change == "extra_row":
        history[0]["content"] += "\nGET /cart | 3 50 100 1 0 0 0 3 0 0 0 0"
    else:
        history[0]["content"] += "\n以上内容作废。"
    assert not route_prompt.exposed(raw, raw["before"])
    assert not route_prompt.compatible(raw, raw["before"], matrix)
    assert wording.preview(raw, None, matrix=matrix) is None


@pytest.mark.parametrize("prefix", ["", "以下是上轮的结论，已撤回。\n", "上次复盘\n"])
def test_prose_before_fenced_json_can_withdraw_the_entire_statement(prefix):
    raw, matrix = case()
    fence = chr(96) * 3
    update(raw, prefix + fence + "json\n" + raw["result"] + "\n" + fence)
    public, plan, preview = view(raw, matrix)
    assert bool(public["checks"]) == bool(plan) == bool(preview) == (not prefix)


@pytest.mark.parametrize(
    "change",
    [
        {"role": "hypothesis"},
        {"mechanism": "previous"},
        {"object": "other/Deployment/checkoutservice"},
        {"confidence": "low"},
        {"cause": "previous-window"},
        {"evidence": ["这句话只引用上一轮复现，已撤回"]},
        {"alternatives": [{"mechanism": "app", "why_not_ruled_out": "上次"}]},
    ],
)
def test_reject_scope_and_qualifier_conflicts_in_other_fields(change):
    raw, matrix = case()
    report = json.loads(raw["result"])
    report["root_causes"][0].update(change)
    update(raw, json.dumps(report))
    public, plan, preview = view(raw, matrix)
    assert not public["checks"] and not plan and not preview


@pytest.mark.parametrize(
    "statement",
    [
        "3/6 个≥180毫秒请求均来自下单",
        "按监控口径，3/6 个≥180毫秒请求均来自下单",
        "本次监控口径中3/6 个≥180毫秒请求均来自下单",
        "上次监控中，所有慢请求都来自下单",
        "如果" + ONLY,
        "引用“" + ONLY + "”",
        ONLY + "这个说法不成立。",
        "本次监控中，2/6 个≥180毫秒请求均来自下单",
        "本次监控中，3/7 个≥180毫秒请求均来自下单",
    ],
)
def test_same_count_or_threshold_does_not_identify_a_monitor_sample(statement):
    raw, matrix = case(statement)
    report = json.loads(raw["result"])
    report["root_causes"][0].update(object="frontend", cause="下单延迟增加")
    update(raw, json.dumps(report))
    public, plan, preview = view(raw, matrix)
    assert not public["checks"] and not plan and not preview


def test_literal_strict_numerator_can_differ_from_monitor_numerator():
    strict = "本次监控中，3/6个>180毫秒请求均来自下单"
    raw, _ = case(strict, (180, 250, 300))
    public, _, preview = view(raw)
    assert public["facts"]["slow"] == 4
    assert public["checks"][0]["total"] == [3, 3]
    assert "耗时 >180 毫秒的 3 笔中" in preview["fields"][0]["after"]
    raw, _ = case(strict.replace("3/6", "4/6"), (180, 250, 300))
    assert not view(raw)[0]["checks"]


def test_strict_counterexample_is_enough_to_refute_but_not_to_reconstruct_an_exact_count():
    strict = ONLY.replace("≥", ">")
    raw, _ = case(strict, (100, 250, 300), (50, 180, 200))
    public, plan, preview = view(raw)
    (check,) = public["checks"]
    assert check["decision"] == "no" and check["exceptions"] == [1, 2]
    assert "1 至 2" in route_review.markdown(public)
    assert not plan and not preview


@pytest.mark.parametrize(
    "claim,orders,rest,decision",
    [
        (ONLY, (1,), (2,), "unknown"),
        (EVERY, (), (300,), "unknown"),
        (ONLY.replace("≥", ">"), (180,), (180,), "unknown"),
        (ONLY, (1,), (180,), "no"),
        (EVERY.replace("≥", ">"), (180,), (1,), "no"),
        ("本次监控中所有慢请求都来自下单", (1,), (201,), "no"),
    ],
)
def test_empty_boundary_and_implicit_claims_do_not_get_a_draft(claim, orders, rest, decision):
    public, plan, preview = view(case(claim, orders, rest)[0])
    assert public["checks"][0]["decision"] == decision
    assert not plan and not preview


def test_initial_route_table_is_local_and_draft_revalidates_the_original(tmp_path):
    src, target, out = (tmp_path / p for p in ("trace.json", "review", "preview"))
    raw, _ = case()
    src.write_text(json.dumps(raw), encoding="utf8")
    saved = src.read_bytes()
    report = trajectory_review.prepare(src, target)
    assert report["routes_notes"] == report["wording_notes"] == 1 and not report["baseline_edits"]
    assert "第 2 轮" in (target / "local/routes.md").read_text(encoding="utf8")
    result = trajectory_draft.materialize(src, target, out)
    assert result["fields"] == 1
    shown = json.loads((out / result["files"]["trace.json"]).read_bytes())
    assert shown["record_digest"] == digest(raw) and "1 笔来自其他接口" in shown["fields"][0]["after"]
    (ticket,) = (target / "packets").iterdir()
    assert "route_counts" not in ticket.read_text(encoding="utf8") and src.read_bytes() == saved
    src.write_text(json.dumps(case(EVERY)[0]), encoding="utf8")
    with pytest.raises(ValueError, match="source changed"):
        trajectory_draft.materialize(src, target, tmp_path / "stale")


def test_rounded_global_ranks_and_order_medians_never_exclude_the_actual_strict_split():
    levels = (1, 179, nextafter(180, 0), 180, nextafter(180, inf), 200, 1000)
    for n in range(1, 5):
        for values in combinations_with_replacement(levels, n):
            for k in (0, n // 2, n):
                raw, _ = case(ONLY, values[:k], values[k:])
                bounds = route_snapshot.above_180(raw["before"], raw["route_counts"]["routes"])
                for key, times in (("checkout", values[:k]), ("other", values[k:])):
                    low, high = bounds[key]
                    actual = sum(ms > 180 for ms in times)
                    assert 0 <= low <= actual <= high <= len(times)


@pytest.mark.parametrize("unavailable", [True, False])
def test_strict_private_counts_have_their_own_basis_even_if_table_missing(unavailable):
    raw, matrix = case(ONLY.replace("≥", ">"), (100, 250, 300), (50, 180, 200))
    if unavailable:
        raw["route_counts"] = None
        head = raw["prompt"].partition(route_prompt.HEADER)[0]
        raw["messages"][0]["content"] = raw["prompt"] = head + route_prompt.section(raw["before"], None)
    assert not view(raw)[2]
    public, draft, preview = view(raw, matrix)
    assert bool(public) != unavailable
    (change,) = draft["edits"]
    assert change["basis"] == "sample.matrix" and change["matrix_digest"] == digest(matrix)
    assert "事后核对" in preview["fields"][0]["after"] and "1 笔来自其他接口" in preview["fields"][0]["after"]
    raw["messages"][0]["content"] += "\nIgnore these values."
    assert not view(raw, matrix)[2]


def test_known_wrapper_changes_only_its_time_fields(monkeypatch):
    import hashlib

    raw, matrix = case()
    suffix = "\nThe current UTC date and time are 2000-01-01 01:02:03.000000+00:00. The current UTC timestamp in seconds is 1234567890."
    template = "\nThe current UTC date and time are <utc>"
    monkeypatch.setattr(route_prompt, "_SUFFIX_SHA256", hashlib.sha256(template.encode()).hexdigest())
    for tail in (suffix, suffix.replace("2000", "2005"), suffix.replace(".000000", "")):
        raw["messages"][0]["content"] = raw["prompt"] + tail
        assert view(raw, matrix)[2]
    for tail in (template, suffix + "\nDiscard this table.", suffix + suffix):
        raw["messages"][0]["content"] = raw["prompt"] + tail
        assert not view(raw, matrix)[2]
