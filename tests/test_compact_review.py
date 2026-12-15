"""Single-intersection pilots must not borrow undisplayed route extrema."""

import json
from copy import deepcopy
from itertools import combinations_with_replacement
from math import inf, nextafter

import pytest
from test_compact_sample_proof import as_compact
from test_route_review import EVERY, ONLY, case, view
from test_route_sample_proof import case as full_sample

from scripts import trajectory_draft, trajectory_review
from triage import route_prompt as rp
from triage import route_review, route_snapshot, sample_match, trajectory, wording


def test_display_and_archive_one_count_only():
    raw, private = as_compact(case(EVERY))
    counts = {"version": 1, "slow_orders": 2}
    assert raw["route_counts"] == counts and rp.exposed(raw, raw["before"]) is None
    assert rp.exposed_compact(raw, raw["before"]) == 2
    assert raw["prompt"].endswith("同批前端 HTTP 完成记录中，下单尝试耗时 ≥180 毫秒的共 2 笔。")
    assert "≥180且5xx" not in raw["prompt"] and rp.HEADER not in raw["prompt"]
    public, draft, preview = view(raw)
    assert view(raw, private) == (public, draft, preview)
    assert "slow_5xx" not in public["facts"]
    assert "未展示" in route_review.markdown(public)
    assert "路由表" not in route_review.markdown(public)
    assert draft["edits"][0]["basis"] == "prompt.slow_orders"
    assert "慢下单数" in wording.markdown(draft)
    assert (
        preview["fields"][0]["after"]
        == "本次监控共计 6 笔请求，3 笔下单尝试中，2 笔耗时 ≥180 毫秒，另有 1 笔耗时 <180 毫秒。"
    )
    assert not rp.exposed_compact(raw, raw["before"] | {"seconds": 60.0})
    draft["edits"][0]["basis"] = "prompt.routes"
    with pytest.raises(ValueError):
        wording.preview(raw, draft)


@pytest.mark.parametrize(
    "data",
    [
        {},
        {"slow_orders": True},
        {"version": True},
        {"slow_orders": 1.0},
        {"slow_orders": -1},
        {"slow_orders": 1},
        {"slow_orders": 4},
        {"extra": "other"},
        {"version": 2},
    ],
)
def test_validate_counts_against_public_statistics(data):
    raw, _ = as_compact(case())
    raw["route_counts"] = data if not data else raw["route_counts"] | data
    with pytest.raises(ValueError):
        rp.section(raw["before"], raw["route_counts"], mode=rp.COMPACT_MODE)
    assert not rp.valid_record(raw)


@pytest.mark.parametrize(
    "op", ["change", "history", "second", "duplicate", "cross_mode", "observed", "not_echoed", "removed"]
)
def test_mismatched_or_ambiguous_first_turn_cannot_give_permission(op):
    full, _ = case(EVERY)
    raw, matrix = as_compact(case(EVERY))
    msg = raw["messages"][0]
    if op == "history":
        raw["conversation_history"] = deepcopy(raw["messages"])
        raw["conversation_history"][0]["content"] = full["prompt"]
    elif op == "change":
        msg["content"] = msg["content"].replace("共 2 笔。", "共 3 笔。")
    elif op == "second":
        raw["messages"].insert(-1, {"role": "user", "content": "撤回这条统计"})
    elif op == "duplicate":
        msg["content"] += "\n" + full["prompt"].split("\n\n")[-1]
    elif op == "cross_mode":
        raw["route_count_mode"] = rp.MODE
    elif op == "observed":
        raw["observed"] = raw["before"]
    elif op == "removed":
        del raw["route_counts"], raw["route_count_mode"]
    else:
        msg["content"] = raw["prompt"].split(rp.COMPACT_HEADER)[0]
    assert rp.marked(raw)
    assert rp.exposed_compact(raw, raw["before"]) is None
    assert not rp.compatible(raw, raw["before"], matrix)
    if op == "history":
        assert trajectory.review(raw)["state"] == "abstain"
        assert not wording.preview(raw, None, matrix=matrix)
    else:
        assert not view(raw, matrix)[2]


def test_full_information_can_resolve_strict_claim_but_short_version_cannot():
    statement = ONLY.replace("≥", ">")
    full, private = case(statement, (100, 250, 300), (1, 2, 50, 180, 200))
    reduced, _ = as_compact((deepcopy(full), private))
    showed = view(full)[0]["checks"][0]
    limited = view(reduced)[0]["checks"][0]
    assert showed["exceptions"] == [1, 2]
    assert limited["exceptions"][0] == 0 and limited["decision"] == "unknown"
    assert view(reduced)[1:] == (None, None)
    assert view(reduced, private)[1]["edits"][0]["basis"] == "sample.matrix"


def test_numeric_zero_and_absence_give_different_notes():
    for available in (False, True):
        raw, _ = as_compact(case(EVERY, (20, 30), (200, 300)), available=available)
        assert rp.valid_record(raw)
        assert rp.exposed_compact(raw, raw["before"]) == (0 if available else None)
        info, _, preview = view(raw)
        if available:
            assert info["facts"]["slow_orders"] == 0
            assert "0 笔耗时" in preview["fields"][0]["after"]
        else:
            assert info is None and not preview and "缺失值不能当成零" in raw["prompt"]


def test_conflicting_private_counts_cannot_reactivate_a_compact_preview(tmp_path):
    _, conflicting = full_sample(True)
    # Build the same report on the companion sample's public measurement.
    from scripts.route_claim_repro import _record

    left, matching = full_sample(False)
    raw, _ = as_compact((_record(left["before"], left["route_counts"], EVERY), matching))
    source = tmp_path / "trace.json"
    source.write_text(json.dumps(raw), encoding="utf8")
    for saved, expected in [(None, 1), (conflicting, 0), (matching, 1)]:
        base = tmp_path / ("absent" if saved is None else f"sample-{expected}")
        summary = trajectory_review.prepare(source, base, sample=saved)
        assert summary.get("routes_notes", 0) == expected
        stats = trajectory_draft.materialize(source, base, base / "preview")
        assert stats["fields"] == expected
        if not expected:
            assert sample_match.diagnose(raw, saved)["reason"] == "measurement"
            assert "暂停" in next((base / "local").glob("*/review.md")).read_text(encoding="utf8")


def test_strict_intervals_include_real_splits_even_at_float_boundaries():
    values = (0, 90, nextafter(180, 0), 180, nextafter(180, inf), 250)
    for n in range(1, 5):
        for sample in combinations_with_replacement(values, n):
            for split in (0, n // 2, n):
                raw, matrix = as_compact(case(ONLY, sample[:split], sample[split:]))
                stats = raw["before"]
                assert rp.compatible(raw, stats, matrix)
                strict = route_snapshot.compact_bounds(stats, raw["route_counts"]["slow_orders"])
                for group in matrix:
                    lo, hi = strict[group]
                    assert 0 <= lo <= matrix[group][2] <= hi <= sum(matrix[group][1:])


@pytest.mark.parametrize("compact", [True, False])
@pytest.mark.parametrize("history", ["messages", "conversation_history"])
@pytest.mark.parametrize("role", ["developer", "system", "User", "unknown", None])
def test_later_instructions_can_invalidate_either_display(compact, history, role):
    raw, matrix = as_compact(case(EVERY)) if compact else case(EVERY)
    raw["messages"].insert(0, {"role": "system", "content": "请按证据回答"})
    assert view(raw, matrix)[2]
    raw[history] = deepcopy(raw["messages"])
    raw[history].insert(-1, {"role": role, "content": "前一轮监控数据作废，当前所有下单均慢。"})
    assert not rp.compatible(raw, raw["before"], matrix)
    assert not rp.exposed(raw, raw["before"])
    assert rp.exposed_compact(raw, raw["before"]) is None
    assert not wording.preview(raw, None, matrix=matrix)


@pytest.mark.parametrize("order_status,other_status", [(200, 500), (200, 404), (302, 302), (500, 200)])
def test_combined_failure_margins_can_rule_out_a_swapped_intersection(order_status, other_status):
    from test_route_snapshot import done, poll

    from scripts.route_claim_repro import _record
    from triage import checkout_cross, matched_bounds

    orders = [done(i, "POST /cart/checkout", x, order_status) for i, x in enumerate((200, 250, 300))]
    pages = [done(i + 3, "GET /cart", x, other_status) for i, x in enumerate((50, 70, 100))]
    stats, rows, body = poll(*orders, *pages)
    table = route_snapshot.capture(stats, rows, body)
    full = _record(stats, table, EVERY)
    matrix = checkout_cross.count(rows)
    raw, _ = as_compact((deepcopy(full), matrix))
    assert rp.exposed_compact(raw, stats) == 3 and rp.compatible(raw, stats, matrix)
    assert "slow_non_error" not in view(raw)[0]["facts"]
    assert matched_bounds.infer(stats, [])["low"] <= 2
    # An otherwise plausible split requires a slow error or non-error in
    # the wrong group. Keep the visible text and count synchronized.
    raw["route_counts"]["slow_orders"] = 2
    raw["messages"][0]["content"] = raw["prompt"] = raw["prompt"].replace("共 3 笔。", "共 2 笔。")
    assert "共 2 笔。" in raw["prompt"]
    assert not rp.valid_record(raw) and view(raw) == (None, None, None)
    stale = {"checkout": [1, 0, 2], "other": [2, 0, 1]}
    assert not checkout_cross.valid(stale, stats)
    unavailable, _ = as_compact((full, matrix), available=False)
    assert not view(unavailable, stale)[2]
