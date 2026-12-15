"""Reproduce false recovery decisions from synthetic frontend logs. No cluster or model."""
import json
from types import SimpleNamespace

import pytest

from triage import remediate as rem
from triage.kube import KubeResult


def completed(rid=None, status=200, ms=12, path="/cart/checkout"):
    event = {"message": "request complete", "http.req.path": path, "http.resp.status": status, "http.resp.took_ms": ms}
    if rid is not None:
        event["http.req.id"] = rid
    return event


def refused(rid=None, **extra):
    event = {"message": "request error", "http.req.path": "/cart/checkout",
             "error": "failed to charge card: Sorry, we cannot process visa_electron credit cards."}
    if rid is not None:
        event["http.req.id"] = rid
    return {**event, **extra}


def logs(rows):
    return "\n".join(r if isinstance(r, str) else json.dumps(r) for r in rows)


def observe(*events, home=40, home_ms=12):
    lines = logs([completed(f"page-{i}", ms=home_ms, path="/") for i in range(home)] + list(events))
    lc = SimpleNamespace(_run=lambda args, timeout: KubeResult(True, lines))
    return rem.observe(lc, "2026-12-15T00:00:00Z", min_seconds=0, max_seconds=0, sleep=lambda _: pytest.fail("unexpected poll"))


def test_one_decline_can_only_offset_the_same_completed_checkout_once():
    # Error lines can be interleaved, duplicated or missing a corresponding completion in this poll.
    obs = observe(refused("declined"), completed("different", 500), refused("declined"),
                  completed("ok"), completed("declined", 500), refused("outside-window"))
    assert obs["http_500"] == obs["checkout_failed"] == 2
    assert obs["card_rejected"] == 1 and obs["legacy_card_rejected"] == 0
    assert not obs["resolved"]
    healthy = observe(completed("ok"), completed("declined", 500), refused("declined"))
    assert healthy["resolved"] and healthy["checkout_succeeded"] == 1
    assert rem.improved(obs, healthy)


@pytest.mark.parametrize("error", [
    refused(), refused("other"), refused("failed", **{"http.req.path": "/cart"}),
    refused("failed", message="debug"), refused("failed", session="b05e0001-monitor"),
    refused("failed", error="cannot process the order. Try different credit cards"),
    refused("failed", error="timeout", unrelated="cannot process visa_electron credit cards"),
])
def test_unrelated_unkeyed_or_synthetic_error_cannot_excuse_a_keyed_500(error):
    obs = observe(completed("ok"), completed("failed", 500), error)
    assert not obs["resolved"] and obs["card_rejected"] == 0


def test_a_rejection_for_a_success_or_non_500_is_never_subtracted():
    for status in (200, 400, 502, 503):
        obs = observe(refused("other"), completed("other", status), completed("broken", 500))
        assert obs["card_rejected"] == 0 and not obs["resolved"]


def test_legacy_no_ids_still_count_identical_requests_and_mark_approximate_matching():
    obs = observe(completed(), completed(), completed(status=500), refused())
    assert obs["checkout_attempts"] == 3 and not obs["duplicate_requests"]
    assert obs["card_rejected"] == obs["legacy_card_rejected"] == 1 and obs["resolved"]
    mixed = observe(completed("ok"), completed(status=500), refused())
    assert not mixed["resolved"] and mixed["card_rejected"] == 0


def test_each_poll_rebuilds_ids_and_duplicate_completions_do_not_end_wait():
    orders = [completed("same"), completed("same")]
    first = logs(orders + [refused("stale")])
    last = logs(orders + [completed("stale", 500)] + [completed(path="/")] * 30)
    sequence = iter([first, last])
    lc = SimpleNamespace(_run=lambda args, timeout: KubeResult(True, next(sequence)))
    waited = []
    obs = rem.observe(lc, "x", min_seconds=0, max_seconds=15, sleep=waited.append)
    assert waited == [15] and obs["checkout_attempts"] == 2 and obs["duplicate_requests"] == 1
    assert obs["requests"] == 32 and not obs["card_rejected"] and not obs["resolved"]


def test_conflicting_id_is_not_a_success_and_repeats_do_not_fill_sample_quota():
    conflict = observe(completed("x"), completed("x", status=500), completed("ok"))
    assert conflict["invalid_requests"] == 1 and conflict["observation_error"] and not conflict["resolved"]
    repeated = observe(*([completed("one")] * 40), home=28)
    assert repeated["requests"] == 29 and repeated["duplicate_requests"] == 39 and not repeated["resolved"]


@pytest.mark.parametrize("field,bad", [
    ("http.resp.status", None), ("http.resp.status", "200.5"), ("http.resp.status", 0),
    ("http.resp.status", 600), ("http.resp.status", True), ("http.req.path", None),
    ("http.resp.took_ms", None), ("http.resp.took_ms", -1), ("http.resp.took_ms", "broken"),
    ("http.resp.took_ms", float("nan")), ("http.resp.took_ms", "inf"), ("http.resp.took_ms", False),
    ("http.resp.took_ms", []), ("http.resp.took_ms", 10**400), ("http.resp.took_ms", "1_0"),
])
def test_corrupt_completion_is_not_zero_or_success(field, bad):
    rec = completed("bad")
    if bad is None:
        del rec[field]
    else:
        rec[field] = bad
    obs = observe(rec, completed("a"), completed("b"))
    assert obs["invalid_requests"] == 1 and obs["requests"] == 42
    assert obs["observation_error"] and not obs["resolved"]
    assert "无法判断" in rem.describe(obs)
    healthy = observe(completed("ok"))
    assert not rem.improved(healthy, obs) and not rem.improved(obs, healthy)


def test_broken_json_that_mentions_a_completion_blocks_success_but_other_lines_do_not():
    bad = observe('{"message":"request complete",', completed("a"), completed("b"))
    assert bad["observation_error"] and not bad["resolved"]
    good = observe("booting", "not a JSON log", {"message": "ready"}, completed("a", status="200", ms="0"))
    assert good["resolved"] and good["checkout_p50_ms"] == 0


@pytest.mark.parametrize("status", [302, 400, 422, 500, 502])
def test_no_success_cannot_prove_recovery_even_when_every_page_is_quick(status):
    before = observe(completed("a", 500), completed("b", 500), home_ms=500)
    after = observe(completed("a", status), completed("b", status))
    assert after["checkout_succeeded"] == 0 and after["checkout_failed"] == 2
    assert not after["resolved"] and not rem.improved(before, after)
    partial = observe(completed("ok"), completed("failed", status))
    assert not partial["resolved"]


def test_all_cards_declined_is_inconclusive_even_in_legacy_mode():
    for rid in ("declined", None):
        declined = observe(completed(rid, 500), refused(rid))
        assert declined["card_rejected"] == 1 and not declined["resolved"]
        assert not rem.improved(observe(completed("a", 500)), declined)


def test_fast_422_does_not_resolve_failed_500_checkout():
    before = observe(completed("ok"), completed("broken", 500))
    after = observe(completed("ok"), completed("broken", 422))
    assert after["http_500"] == 0 and after["checkout_failed"] == 1
    assert not rem.improved(before, after)


def test_checkout_median_is_independent_of_overall_tail_and_compared_before_rounding():
    fast = observe(completed("a", ms=199), completed("b", ms=201), home=400)
    slow = observe(completed("a", ms=199), completed("b", ms=202), home=400)
    assert fast["checkout_p50_ms"] == 200 and fast["resolved"]
    assert slow["checkout_p50_ms"] == 200.5 and not slow["resolved"]
    assert slow["share_slow"] < 0.02 and "下单请求耗时中位数 200.5 毫秒" in rem.describe(slow, checkout=True)
    fast_orders_slow_pages = observe(completed("ok"), home_ms=500)
    assert not rem.improved(fast_orders_slow_pages, slow)
    # Removing a hard outage while the order path is still slow can be a partial improvement.
    assert rem.improved(observe(completed("failed", 500)), slow)


def test_slow_share_just_above_two_percent_is_not_rounded_into_recovery():
    obs = observe(completed("ok"), completed("slow", ms=180, path="/"), home=47)
    assert obs["share_slow"] == 0.020 and not obs["resolved"]
    assert observe(completed("ok"), completed("slow", ms=180, path="/"), home=48)["resolved"]


def test_improved_refuses_broken_summary_timing_even_if_marked_resolved():
    healthy = observe(completed("ok"))
    for ms in ("?", float("nan"), False, -1):
        bad = {**healthy, "checkout_p50_ms": ms}
        assert not rem.improved(healthy, bad)
        assert not rem.improved(bad, healthy)


@pytest.mark.parametrize("cpu", ["9999m", "4001m", "5", "1\n", "100m\n", "0", "10.5m"])
def test_cpu_limits_really_stop_at_four_cores(cpu):
    cmds, error = rem.to_kubectl({"op": "set_cpu_limit", "deployment": "frontend", "cpu": cpu})
    assert error and not cmds


@pytest.mark.parametrize("cpu", ["10m", "500m", "3999m", "4000m", "4", 1])
def test_original_cpu_units_still_work(cpu):
    cmds, error = rem.to_kubectl({"op": "set_cpu_limit", "deployment": "frontend", "cpu": cpu})
    assert not error and f"--limits=cpu={cpu}" in cmds[0]


@pytest.mark.parametrize("args", [
    {"op": "set_env", "deployment": "frontend", "name": "A\n", "value": "x"},
    {"op": "set_env", "deployment": "frontend", "name": "A", "value": "x\n"},
    {"op": "unset_env", "deployment": "frontend", "name": "A\n"},
    {"op": "set_env", "deployment": "frontend", "name": "A", "value": None},
    {"op": "set_env", "deployment": "frontend", "name": "A"},
    {"op": "set_service_selector", "service": "frontend", "app": "frontend\n"},
])
def test_malformed_action_arguments_cannot_reach_runner(args):
    cmds, error = rem.to_kubectl(args)
    assert error and not cmds
