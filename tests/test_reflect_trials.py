"""Synthetic frontend windows and real loop verification for reflection material."""

import json
import re
from types import SimpleNamespace

from boutique import reflect
from scripts import holmes_loop as loop
from triage import remediate


def window(slow, *, slow_orders=False):
    # The two successful orders can trade places with slow page views
    # without changing any of the frontend-wide latency statistics.
    first = 0 if slow_orders else 2
    rows = [
        {
            "message": "request complete",
            "http.req.id": str(i),
            "http.req.path": "/cart/checkout" if i < 2 else "/",
            "http.resp.status": 200,
            "http.resp.took_ms": 300 if first <= i < first + slow else 10,
        }
        for i in range(100)
    ]
    reply = SimpleNamespace(ok=True, stdout="\n".join(map(json.dumps, rows)))
    frontend = SimpleNamespace(_run=lambda *_: reply)
    return remediate.observe(frontend, "start", min_seconds=75, max_seconds=75, sleep=lambda _: None)


def record(monkeypatch, before, *windows, targets, outcome, per_action=False, failed=None):
    actions = [{"op": "set_cpu_limit", "deployment": name, "cpu": "1"} for name in targets]
    rnd = {"round": 1, "plan": {"actions": actions}, "observation": None}
    pending = iter(windows)
    changed = set()

    def command(args, timeout):
        # Let apply_actions build the actual multi-command status string.
        verb, target = args[2], args[4].removeprefix("deployment/")
        assert verb in ("set", "rollout")
        if verb == "set":
            changed.add(target)
            return SimpleNamespace(ok=True, stdout="x" * 180, stderr="")
        ok = target != failed or target not in changed
        return SimpleNamespace(ok=ok, stdout="", stderr="" if ok else "timeout")

    def restore(lc, snapshot):
        changed.clear()
        changed.update(snapshot)
        return []

    with monkeypatch.context() as patch:
        patch.setattr(loop, "time", SimpleNamespace(sleep=lambda *_: None))
        patch.setattr(loop, "now_iso", lambda: "now")
        patch.setattr(loop, "_snapshot", lambda lc: changed.copy())
        patch.setattr(remediate, "restore_to", restore)
        patch.setattr(remediate, "observe", lambda *_: next(pending))
        loop.verify_actions(SimpleNamespace(_run=command), actions, before, rnd, verify_each=per_action)
    assert not list(pending)
    return {
        "before": before,
        "verification": "per_action" if per_action else "batch",
        "rounds": [rnd],
        "outcome": outcome,
    }


def test_opposite_kept_actions_are_distinguishable_only_in_verified_material(
    monkeypatch,
):
    def run(*counts):
        return record(
            monkeypatch,
            window(80),
            *map(window, counts),
            targets=("frontend", "cartservice"),
            outcome="rounds_exhausted",
            per_action=True,
        )

    # Both end with 30 slow requests. One keeps only the first change,
    # the other only the second. A round-level summary loses the distinction.
    left, right = run(36, 35, 32, 30), run(77, 70, 70, 30)
    a, b = left["rounds"][0], right["rounds"][0]
    assert a["kept"] is b["kept"] is None
    assert a["actions"] == b["actions"] and a["observation"] == b["observation"]
    assert [trial["kept"] for trial in a["trials"]] == [True, False]
    assert [trial["kept"] for trial in b["trials"]] == [False, True]
    assert reflect.material(left, "slow", "B") == reflect.material(right, "slow", "B")

    first, second = [reflect.material(item, "slow", "C") for item in (left, right)]
    assert first != second
    for text, counts in ((first, (36, 35, 32, 30)), (second, (77, 70, 30))):
        for label in (
            "操作 #1",
            "操作 #2",
            "已保留",
            "已撤销",
            "首测",
            "重测",
            "撤销后",
        ):
            assert label in text
        for count in counts:
            assert re.search(rf"(?<!\d){count} 个", text)


def test_rollout_failure_after_long_success_prefix_and_unexecuted_tail(monkeypatch):
    failed = record(
        monkeypatch,
        window(80),
        window(0),
        targets=("frontend", "cartservice", "checkoutservice"),
        failed="cartservice",
        outcome="resolved_without_verified_fix",
    )
    failed["recovery_stage"] = "after_rollback"
    [rnd] = failed["rounds"]
    assert rnd["action_numbers"] == [1, 2] and rnd["decision"] == "execution_failed"
    assert rnd["observation"] is None and rnd["after_rollback"]["resolved"]
    action = rnd["actions"][1]
    assert action["ok"] is False and action["result"].index("失败") > 160
    text = reflect.material(failed, "slow", "C")
    for label in ("执行失败", "未执行", "撤销后"):
        assert label in text
    assert re.search(r"(?<!\d)0 个", text)
    assert "已保留" not in text


def test_checkout_only_recovery_exposes_both_order_medians(monkeypatch):
    before, after = window(2, slow_orders=True), window(2)
    for field in ("slow_180ms", "p50_ms", "p90_ms", "p99_ms", "checkout_failed"):
        assert before[field] == after[field]
    assert not before["resolved"] and after["resolved"]
    verified = record(
        monkeypatch,
        before,
        after,
        targets=("checkoutservice",),
        outcome="resolved",
    )
    assert verified["rounds"][0]["kept"] is True
    text = reflect.material(verified, "slow", "C")
    assert "下单请求耗时中位数 300 毫秒" in text
    assert "下单请求耗时中位数 10 毫秒" in text


def pair(monkeypatch):
    return record(
        monkeypatch,
        window(80),
        *map(window, (36, 35, 32, 30)),
        targets=("frontend", "cartservice"),
        outcome="rounds_exhausted",
        per_action=True,
    )


def test_partial_records_never_fall_back_to_a_misleading_round_summary(monkeypatch):
    import copy

    import pytest

    source = pair(monkeypatch)
    for change in (
        lambda r: r.update(outcome="resolved"),
        lambda r: r.update(reset_error=""),
        lambda r: r.update(verification="batch"),
        lambda r: r.pop("verification"),
        lambda r: r["rounds"][0].pop("trials"),
        lambda r: r["rounds"][0].update(trials=[]),
        lambda r: r["rounds"][0].update(kept=True),
        lambda r: r["rounds"][0]["trials"][1].update(action_numbers=[1]),
        lambda r: r["rounds"][0]["trials"][1].update(before=window(80)),
        lambda r: r["rounds"][0]["trials"][1].pop("after_rollback"),
        lambda r: r["rounds"][0]["trials"][1].update(effective_observation=window(32)),
        lambda r: r["rounds"][0]["actions"][0].update(accepted=False),
        lambda r: r["rounds"][0]["actions"][1].update(ok=False),
    ):
        changed = copy.deepcopy(source)
        change(changed)
        with pytest.raises(ValueError):
            reflect.material(changed, "slow", "C")


def test_same_actions_as_a_batch_are_only_jointly_attributable(monkeypatch):
    measured = record(
        monkeypatch,
        window(80),
        window(10),
        targets=("frontend", "cartservice"),
        outcome="rounds_exhausted",
    )
    text = reflect.material(measured, "slow", "C")
    assert "无法单独判断" in text and text.count("操作前") == 2
    assert text.count("首测") == 1 and text.count("已保留") == 1
    assert "x" * 100 not in text


def test_engineer_arm_uses_own_baseline_and_retests_without_agent_outcomes(monkeypatch):
    investigation = pair(monkeypatch)
    investigation["rounds"][0]["plan"]["expect"] = "PRIVATE_EXPECTATION"
    independent = {
        "before": window(66),
        "resolved": True,
        "steps": [{"n": 1, "operation": "独立操作", "observation_first": window(55), "observation": window(0)}],
    }
    text = reflect.material(investigation, "slow", "D", fix=independent)
    for count in (66, 55, 0):
        assert f"其中 {count} 个耗时" in text
    for hidden in (
        "PRIVATE_EXPECTATION",
        "其中 80 个耗时",
        "其中 36 个耗时",
        "其中 30 个耗时",
        "已保留",
        "已撤销",
    ):
        assert hidden not in text
    assert "首测" in text and "重测" in text
