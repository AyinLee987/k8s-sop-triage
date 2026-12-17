"""Check the calibration controls independently from the wording trial and its scoring logic."""

import re
from collections import Counter
from statistics import median

from scripts.wording_controls import controls


def _numbers(text):
    return [int(n) for n in re.findall(r"[0-9]+", text)]


def test_fixed_calibration_coverage_and_sentence_boundaries():
    items = controls()
    assert len(items) == len({c for _, c, _ in items.values()}) == len({e for e, _, _ in items.values()}) == 8
    assert Counter(k for _, _, k in items.values()) == {"supported": 4, "contradicted": 2, "unproven": 2}
    for evidence, claim, _ in items.values():
        assert 1 <= evidence.count("。") <= 2 and evidence.endswith("。")
        assert claim.count("。") == 1 and claim.endswith("。")
        assert not set(":：;；\n").intersection(evidence + claim)
    items.clear()
    assert len(controls()) == 8


def test_matched_rows_and_denominators():
    items = controls()
    evidence, claim, label = items["limited_page"]
    total, shown, errors = _numbers(evidence)
    assert 0 < errors <= shown < total
    assert _numbers(claim) == [total - shown] and label == "supported"

    evidence, claim, label = items["complete_page"]
    total, probes = _numbers(evidence)
    assert "全部显示" in evidence and "命中记录" in claim
    assert _numbers(claim) == [total - probes] != [total] and label == "contradicted"

    evidence, claim, label = items["sample_rate"]
    total, orders, failed = _numbers(evidence)
    (percent,) = _numbers(claim)
    assert "下单失败率" in claim and "%" in claim
    assert percent * orders == failed * 100 != percent * total and label == "supported"


def test_medians_are_recomputed_after_removal():
    evidence, claim, label = controls()["drop_slowest"]
    values = _numbers(evidence)
    assert len(values) == 7 and "最慢" in claim
    assert median(values) == median(sorted(values)[:-1]) == _numbers(claim)[0]
    assert label == "supported"

    evidence, claim, label = controls()["odd_median"]
    n, threshold = _numbers(claim)
    samples = _numbers(evidence)
    assert n == len(samples) == 5 and "低于" in claim
    assert median(samples) > threshold and label == "contradicted"


def test_linked_follow_is_distinct_from_order_without_a_link():
    linked, claim, supported = controls()["linked_redirect"]
    assert "这次 302 的自动跟随" in linked and "/cart" in linked and "/cart" in claim
    assert supported == "supported"
    ordered, claim, unresolved = controls()["session_order"]
    assert "没有记录跳转目标" in ordered and "/profile" in claim
    assert "下一条可见请求是 GET /profile" in ordered and unresolved == "unproven"


def test_same_sample_summary_allows_two_different_failed_request_durations():
    evidence, claim, label = controls()["sample_identity"]
    count, failures, status, duration, logged_status = _numbers(evidence)
    assert _numbers(claim) == [count, status, duration] and label == "unproven"
    assert status == logged_status == 500
    # Either failed request can be the one selected by the monitor. Only
    # the first one appears in the service log excerpt in both scenarios.
    logged = (status, duration)
    observed = []
    for selected in (logged, (status, duration + 75)):
        sample = [(200, 40)] * (count - 1) + [selected]
        errors = [ms for code, ms in sample if code == status]
        assert len(errors) == failures == 1
        observed.append(errors[0] == duration)
    assert observed == [True, False]
