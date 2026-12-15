"""Check which evidence survives, independently of the number of permitted tool calls."""

from copy import deepcopy

import pytest
from test_log_sample_replay import display_stub

from experiments.log_sample import (
    backend,
    complement,
    evaluate,
    retention,
    stress_worlds,
)


@pytest.fixture(scope="module")
def data():
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(backend, "source", display_stub)
        worlds = stress_worlds.fixtures()
        result = evaluate.run(None, worlds, arms=complement.ARMS, choose=complement.choose)
        return worlds, result


def test_hidden_pair_is_observationally_indistinguishable(data):
    worlds, result = data
    view = retention.annotate(result, worlds, "development", 271828)
    check = view["stress"]["retention"]
    assert check["identical_pairs"]
    for a, b in check["identical_pairs"]:
        left = result["records"][a]
        right = result["records"][b]
        assert left["paths"] == right["paths"] and left["truth"] != right["truth"]
        assert check["pool"][a] == check["pool"][b]
        assert check["pool"][a]["decision"] == "unknown"
        assert all(path[-1]["decision"] == "unknown" for path in left["paths"].values())
    for arm in complement.ARMS:
        assert check["pool_unknown"] + len(check["missed"][arm]) == result["summary"][arm]["unresolved"]
    text = retention.markdown(view)
    for item in ("开发样本", "补查全部下单", "不能区分", "忽略工具显示上限"):
        assert item in text
    first = next(iter(worlds.values()))["poll"][0]
    assert first["session"] not in text and first["http.req.id"] not in text


def test_opposite_public_refs_and_a_private_route_map_do_not_replace_missing_logs(data):
    worlds, result = data
    pool, _ = retention._all_matches({**next(iter(worlds.values())), "stream": []})
    assert not pool["matched"] and pool["decision"] == "unknown"
    broken = deepcopy(result)
    broken["opposite_pairs"].pop()
    with pytest.raises(ValueError):
        retention.assess(broken, worlds)


def test_reject_query_results_that_differ_across_identical_inputs(data):
    worlds, result = data
    check = retention.assess(result, worlds)
    key = check["identical_pairs"][0][0]
    broken = deepcopy(result)
    broken["records"][key]["paths"]["adaptive"][-1]["matched"] += 1
    with pytest.raises(ValueError, match="indistinguishable"):
        retention.assess(broken, worlds)


def test_frozen_development_case_uses_a_fast_order_when_no_retained_counterexample_is_slow(data):
    worlds, result = data
    change = retention.compare(result)
    assert change["lost"] == []
    assert len(change["gained"]) == 1
    key = change["gained"][0]
    row = result["records"][key]
    assert row["requests"] == 327 and row["slow"] == 11
    assert sum(r["http.req.path"] == "/cart/checkout" for r in worlds[key]["poll"]) == row["slow"]
    original, correction = (row["paths"][k] for k in ("adaptive", "complement"))
    assert original[:2] == correction[:2]
    assert original[-1]["decision"] == "unknown" and correction[-1]["decision"] == "no"
    assert correction[-1]["matched_slow"] == original[-1]["matched_slow"]
    assert correction[-1]["high"] == 10


def test_status_alignment_blocks_internal_counter_leakage_but_keeps_original_replay(data):
    worlds, result = data
    legacy = stress_worlds.fixtures(original=True)
    assert list(legacy) == list(worlds)
    with pytest.raises(ValueError, match="internal monitor counters"):
        retention.assess(result, legacy)
    frozen = retention.annotate(result, legacy, "development", 271828, original=True)
    assert "generation" not in frozen["stress"]
    strict = retention.annotate(result, worlds, "development", 271828)
    assert strict["stress"]["generation"] == "status-aligned-v2"
    assert "全部监控计数" in retention.markdown(strict)
    assert strict["stress"]["retention"] == frozen["stress"]["retention"]
