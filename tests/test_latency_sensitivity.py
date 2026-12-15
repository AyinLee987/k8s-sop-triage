"""Sensitivity is descriptive and conditional. These inputs never require archived data."""

import json
import sys
from copy import deepcopy

import pytest
from test_failure_timing import card, cart, ok, symptom_fixture, trace
from test_frontend_failures import SECRET

from scripts import latency_removal_repro as experiment
from scripts import trajectory_review
from triage import latency_sensitivity as sensitivity
from triage import remediate
from triage.reviewer import packet
from triage.trajectory import review


def case(is_card=True, ms=290, success=502):
    sample, _, _ = symptom_fixture(is_card)
    raw = trace(card(ms) if is_card else cart(), [ok(11, ms=success)])
    raw["messages"][:0] = sample["messages"]
    raw["result"] = raw["messages"][-1]["content"] = sample["result"]
    return raw


def test_even_count_retains_the_upper_median_when_a_smaller_order_is_removed():
    raw = case()
    saved = deepcopy(raw)
    result = experiment.analyse(raw)
    assert raw == saved
    view = result["view"]
    assert view["claim"] == "root_causes.1.explains"
    assert view["report_turn"] == 3 and view["failure_visible"] == 2
    assert view["slow"] == [14, 13]
    assert view["requests"] == [30, 29] and view["display_pct"] == ["46.7%", "44.8%"]
    condition = view["if_included"]
    assert condition["historical"]["checkout_p50_ms"] == condition["arithmetic_checkout_p50_ms"] == [482, 482]
    assert view["if_both_included"]["success_ms"] == 502
    markdown = sensitivity.markdown(view)
    assert "无法确认样本归属" in markdown and "假定" in markdown and "400" in markdown
    assert SECRET not in json.dumps(result) and SECRET not in markdown


def test_odd_order_population_reports_distinct_estimators_and_optional_membership():
    raw = case(success=490)
    raw["messages"][0]["content"] = raw["messages"][0]["content"].replace("下单 8 次", "下单 7 次")
    result = experiment.analyse(raw)
    view = result["view"]
    assert view["orders"] == [7, 6]
    wide = view["if_included"]
    narrow = view["if_both_included"]
    assert wide["historical"]["checkout_p50_ms"] == [482, 502]
    assert wide["arithmetic_checkout_p50_ms"] == [482, 492]
    assert narrow["historical"]["checkout_p50_ms"] == [482, 490]
    assert narrow["arithmetic_checkout_p50_ms"] == [482, 486]
    assert len(result["synthetic"]) == 2
    assert "第 3 轮可见" in sensitivity.markdown(view)


def test_only_one_failure_and_the_old_display_contract_may_be_replayed():
    raw = case()
    obs = {
        "seconds": 150,
        "requests": 30,
        "slow_180ms": 14,
        "share_slow": 14 / 30,
        "p50_ms": 101,
        "p90_ms": 502,
        "p99_ms": 899,
        "http_500": 2,
        "checkout_p50_ms": 482,
        "checkout_attempts": 8,
        "checkout_failed": 2,
        "card_rejected": 1,
    }
    initial = raw["messages"][0]
    initial["content"] = initial["content"].split("最近 ")[0] + remediate.describe(obs, checkout=True)
    assert experiment.analyse(raw) is None


@pytest.mark.parametrize(
    "change",
    ["no_candidate", "bad_precision", "missing_order", "different_last", "overrides", "stale_prompt", "later"],
)
def test_unreliable_inputs_are_not_labels(change):
    raw = case()
    first = raw["messages"][0]
    if change == "no_candidate":
        raw = case(ms=482)
    elif change == "bad_precision":
        first["content"] = first["content"].replace("46.7%", "46.6%")
    elif change == "missing_order":
        first["content"] = first["content"].replace("下单 8 次", "下单 0 次")
    elif change == "different_last":
        raw["result"] += " "
    elif change == "overrides":
        raw["conversation_history"] = deepcopy(raw["messages"])
        raw["conversation_history"][0]["content"] += "更正"
    elif change == "stale_prompt":
        raw["prompt"] = "另一次采集"
    else:
        raw["messages"].insert(-1, {"role": "developer", "content": "撤回原先数据"})
    assert experiment.analyse(raw) is None


@pytest.mark.parametrize("ms", [179, 180])
def test_inclusive_boundary_for_deletion(ms):
    raw = case(ms=ms)
    first = raw["messages"][0]
    first["content"] = first["content"].replace("中位数 101 毫秒", "中位数 179 毫秒")
    assert experiment.analyse(raw)["view"]["slow"] == [14, 14 - int(ms >= 180)]


def test_failure_event_can_be_excluded_as_a_row_but_not_as_a_causal_path():
    raw = case(False)
    result = experiment.analyse(raw)
    assert result.keys() == {"view"}
    view = result["view"]
    assert (
        view["kind"] == "outside_count" and view["failed_requests"] == 4 and view["possible_500_members"] == 0
    )
    text = sensitivity.markdown(view)
    assert "不可能直接计入" in text and "排队" in text


def test_hidden_counter_changes_do_not_affect_conditional_claims():
    raw = case()
    base = experiment.analyse(raw)
    raw["before"] = {"checkout_p50_ms": 0, "requests": 100, "slow_180ms": 100}
    assert experiment.analyse(raw) == base
    assert sensitivity._span([123456789, 123456789.5]) == "123456789 至 123456789.5"


def test_no_cap_based_bound_if_the_largest_time_after_removal_is_unobserved():
    original = {
        "requests": 101,
        "orders": 2,
        "slow": 1,
        "p50_ms": 50,
        "p90_ms": 50,
        "p99_ms": 50,
        "checkout_p50_ms": 50,
    }
    # n=101 has a hidden maximum. n=100 exposes it in the p99.
    assert sensitivity._deletion(original, 10, ()) is None


def test_review_is_local_and_cli_preserves_original_and_refuses_overwrite(tmp_path, monkeypatch):
    raw = case()
    src = tmp_path / "trace.json"
    src.write_text(json.dumps(raw), encoding="utf8")
    saved = src.read_bytes()
    batch = tmp_path / "batch"
    result = trajectory_review.prepare(src, batch)
    assert result["sensitivity_notes"] == 1
    assert "假定" in (batch / "local/sensitivity.md").read_text(encoding="utf8")
    (ticket,) = (batch / "packets").iterdir()
    assert json.loads(ticket.read_bytes()) == packet(review(raw), ticket.stem)
    assert b"if_included" not in ticket.read_bytes()
    dest = tmp_path / "ranks.json"
    monkeypatch.setattr(experiment.trajectory_cost, "sources", lambda _: [src])
    monkeypatch.setattr(sys, "argv", ["replay", "--out", str(dest)])
    experiment.main()
    original = dest.read_bytes()
    assert json.loads(original)["records"]["trace"] == experiment.analyse(raw)
    with pytest.raises(SystemExit):
        experiment.main()
    assert src.read_bytes() == saved and dest.read_bytes() == original


@pytest.mark.parametrize(
    "prior,other",
    [
        ("482 毫秒", "482.0 毫秒"),
        ("101 毫秒", "0101 毫秒"),
        ("最近 150 秒", "最近 0150 秒"),
    ],
)
def test_noncanonical_legacy_text_abstains_in_both_replay_and_local_review(tmp_path, prior, other):
    raw = case()
    first = raw["messages"][0]
    assert prior in first["content"]
    first["content"] = first["content"].replace(prior, other)
    assert not experiment.analyse(raw)
    src = tmp_path / "trace.json"
    src.write_text(json.dumps(raw), encoding="utf8")
    result = trajectory_review.prepare(src, tmp_path / "review")
    assert result.get("sensitivity_notes", 0) == 0


@pytest.mark.parametrize("withdrawal", ["preface", "initial", "two_blocks", "english", "example"])
def test_withdrawn_measurements_and_quoted_summaries_do_not_trigger_results(withdrawal):
    raw = case()
    fence = chr(96) * 3
    post = fence + "json\n" + raw["result"] + "\n" + fence
    if withdrawal == "initial":
        raw["messages"][0]["content"] += "\n以上数据已作废。"
        raw["prompt"] = raw["messages"][0]["content"]
    elif withdrawal == "two_blocks":
        post = post + "\n" + post
    else:
        preface = {
            "english": "Disregard this JSON.",
            "example": "下文只是引用错误报告。",
            "preface": "已撤回。",
        }
        post = preface[withdrawal] + "\n" + post
    raw["messages"][-1]["content"] = raw["result"] = post
    assert experiment.analyse(raw) is None


def test_even_current_median_is_not_a_historical_integer_rank():
    from triage import rank_removal

    rank = {
        "requests": 3,
        "orders": 2,
        "slow": 2,
        "p50_ms": 200,
        "p90_ms": 300,
        "p99_ms": 300,
        "checkout_p50_ms": 200,
    }
    assert rank_removal.solve(rank, 100)["checkout_p50_ms"] == [200, 200]
    for flag in ({"legacy_possible": False}, {"current_template": True}):
        assert rank_removal.solve(rank | flag, 100) is None
        assert rank_removal.witness(rank | flag, 100, "checkout_p50_ms", 200) is None


def test_capped_endpoint_replay_cannot_hide_an_unobserved_tail():
    original = {
        "legacy_possible": True,
        "requests": 101,
        "orders": 2,
        "slow": 1,
        "p50_ms": 50,
        "p90_ms": 50,
        "p99_ms": 50,
        "checkout_p50_ms": 50,
    }
    with pytest.raises(ValueError, match="unobserved tail"):
        experiment.rank_replay.endpoints(original, 10)


def test_conflicting_tool_rows_in_secondary_transcript_stop_both_directions():
    raw = case()
    raw["conversation_history"] = deepcopy(raw["messages"])
    assert experiment.analyse(raw)
    entry = raw["conversation_history"][2]
    assert '"http.resp.took_ms": 290' in entry["content"]
    entry["content"] = entry["content"].replace('"http.resp.took_ms": 290', '"http.resp.took_ms": 400')
    assert experiment.analyse(raw) is None
    raw["messages"], raw["conversation_history"] = raw["conversation_history"], raw["messages"]
    assert experiment.analyse(raw) is None
