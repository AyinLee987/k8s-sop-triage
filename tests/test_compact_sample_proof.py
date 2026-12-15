"""A single displayed ≥180 count is enough for the first-turn proof."""

import json

import pytest
from test_route_sample_proof import _record, case
from test_route_snapshot import done
from test_sample_proof import checkpoint, steps

from triage import checkout_cross, route_prompt, sample_match, sample_proof


def as_compact(pair, *, available=True):
    raw, sample = pair
    stats = raw["before"]
    counts = route_prompt.compact(stats, raw["route_counts"]) if available else None
    assert (counts is not None) == available
    head, sep, _ = raw["prompt"].partition(route_prompt.HEADER)
    assert sep
    text = head + route_prompt.section(stats, counts, mode=route_prompt.COMPACT_MODE)
    raw["messages"][0]["content"] = text
    raw.update(prompt=text, route_count_mode=route_prompt.COMPACT_MODE, route_counts=counts)
    return raw, sample


@pytest.mark.parametrize("all_orders,slow,decision", [(True, 3, "yes"), (False, 2, "no")])
def test_single_count_survives_later_page_conflict_with_its_own_attribution(
    tmp_path, all_orders, slow, decision
):
    full = sample_match.diagnose(*case(all_orders))
    raw, sample = as_compact(case(all_orders))
    current = sample_match.diagnose(raw, sample)
    assert full["version"] == current["version"] == 4
    proof = current["proof"]
    assert proof["route_count_mode"] == route_prompt.COMPACT_MODE
    assert proof["route_ge180"] == slow
    assert proof["initial"] == {"low": slow, "high": slow, "decision": decision}
    assert proof["first"] == checkpoint(1, [], [])
    assert proof["final"] == checkpoint(3, [], [])
    assert steps(proof) == [(2, [1], 3, slow, slow, decision), (3, [2], 2, slow, slow, decision)]
    assert "route_count_mode" not in full["proof"]
    assert all(proof[k] == v for k, v in full["proof"].items() if k != "checksum")
    sample_match.publish(tmp_path, raw, sample)
    saved = sample_match.restore(tmp_path, raw)
    assert saved == {**current, "saved": True}
    for view in (current, saved):
        text = sample_match.markdown(view)
        assert f"精简统计已列出 {slow} 笔慢下单" in text and "无需任何工具页" in text
        assert all(
            x not in text + json.dumps(view) for x in ("初始路由表", "被撤回", "private-", "/cart", "2026-")
        )


@pytest.mark.parametrize("ms", [179, 180])
def test_zero_intersection_is_distinct_from_an_empty_slow_population(tmp_path, ms):
    rows = [done(1, "POST /cart/checkout", 80), done(2, "GET /cart", ms)]
    raw, sample = as_compact(_record(rows, [[done(9)]], "shown"))
    current = sample_match.diagnose(raw, sample)
    assert raw["route_counts"]["slow_orders"] == 0
    assert current["matched"] == 0
    if ms == 180:
        assert current["proof"]["route_ge180"] == 0
        assert current["proof"]["initial"] == {"low": 0, "high": 0, "decision": "no"}
    else:
        assert "proof" not in current
    sample_match.publish(tmp_path, raw, sample)
    assert sample_match.restore(tmp_path, raw) == {**current, "saved": True}


def test_missing_intersection_retains_the_log_only_timeline(tmp_path):
    raw, sample = as_compact(case(False), available=False)
    current = sample_match.diagnose(raw, sample)
    proof = current["proof"]
    assert current["version"] == 3
    assert "route_ge180" not in proof and "route_count_mode" not in proof
    assert proof["initial"] == {"low": 2, "high": 3, "decision": "unknown"}
    assert proof["first"] == checkpoint(2, [1], [1]) and proof["final"] is None
    assert "被撤回" in sample_match.markdown(current)
    sample_match.publish(tmp_path, raw, sample)
    assert sample_match.restore(tmp_path, raw) == {**current, "saved": True}


@pytest.mark.parametrize("page", ["frontend", "completions", "conflict"])
def test_compact_and_private_sources_must_agree_even_before_log_join(tmp_path, page):
    raw, sample = as_compact(case(False, page=page))
    other, wrong = as_compact(case(True, page=page))
    assert raw["before"] == other["before"] and checkout_cross.valid(wrong._matrix, raw["before"])
    assert sample_match.diagnose(raw, wrong)["reason"] == "measurement"
    path = sample_match.publish(tmp_path, raw, sample) / "sample.json"
    path.write_text(json.dumps(json.loads(path.read_bytes()) | {"matrix": wrong._matrix}), encoding="utf8")
    assert sample_match.restore(tmp_path, raw)["reason"] == "invalid"


@pytest.mark.parametrize("edit", ["missing_source", "wrong_mode", "wrong_count", "tool_credit", "fake_compact"])
def test_resealing_does_not_authorize_substitution_of_the_public_source(tmp_path, edit):
    raw, sample = case(False) if edit == "fake_compact" else as_compact(case(False))
    path = sample_match.publish(tmp_path, raw, sample) / "sample.json"
    view = json.loads(path.read_bytes())
    proof = view.pop("proof")
    view["version"] = 2
    if edit == "missing_source":
        del proof["route_count_mode"]
    elif edit == "wrong_mode":
        proof["route_count_mode"] = route_prompt.MODE
    elif edit == "wrong_count":
        proof["route_ge180"] = 3
    elif edit == "tool_credit":
        proof["first"] = checkpoint(2, [1], [1])
    else:
        proof["route_count_mode"] = route_prompt.COMPACT_MODE
    proof.pop("checksum")
    path.write_text(json.dumps(sample_proof._seal(view, proof)), encoding="utf8")
    assert sample_match.restore(tmp_path, raw)["reason"] == "invalid"
