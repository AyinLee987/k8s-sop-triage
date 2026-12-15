"""Local simulations. No kubectl, credential files, Holmes process or holdout bank."""
import json
import subprocess
import types
from pathlib import Path

import pytest
import yaml

from test_loop_e2e import Sim, hl
from triage import lifecycle, remediate
from triage.kube import KubeResult


CPU = {"op": "set_cpu_limit", "deployment": "frontend", "cpu": "1"}
SECOND = {"op": "set_cpu_limit", "deployment": "cartservice", "cpu": "1"}


def window(slow):
    if slow is None:
        return {"requests": 0, "seconds": 75, "resolved": False, "observation_error": "frontend_logs_unavailable"}
    return {"requests": 100, "seconds": 75, "slow_180ms": slow, "share_slow": slow / 100,
            "http_500": 0, "checkout_failed": 0, "checkout_attempts": 3, "resolved": slow <= 2,
            "p50_ms": 80, "p90_ms": 90, "p99_ms": 100}


@pytest.fixture
def lab(tmp_path, monkeypatch):
    sim = Sim()
    monkeypatch.setattr(hl, "REPO", tmp_path)
    monkeypatch.setattr(hl, "KubectlRunner", lambda **kw: sim)
    monkeypatch.setattr(hl, "holmes_env", lambda skills: {})
    monkeypatch.setattr(hl.time, "sleep", lambda seconds: None)
    monkeypatch.setenv("ADMIN_CONTEXT", "offline")
    monkeypatch.setenv("ADMIN_KUBECONFIG", "unused")
    monkeypatch.setenv("LAB_K8S_DIR", "/lab/k8s")
    learn = lifecycle.REPO / "scenarios" / "boutique_hard.yaml"
    scenario = next(s for s in yaml.safe_load(learn.read_text(encoding="utf-8"))["scenarios"] if s["id"] == "BH01")

    def run(plans, windows, *, verify_each=False, code=0, status=0):
        prompts = []
        samples = iter(windows)

        def agent(cmd, **kw):
            plan = plans[len(prompts)]
            prompts.append(cmd[2])
            output = Path(cmd[cmd.index("--json-output-file") + 1])
            answer = plan if isinstance(plan, str) else json.dumps({"actions": plan})
            output.write_text(json.dumps({"result": answer, "total_tokens": 20}), encoding="utf-8")
            return types.SimpleNamespace(returncode=code)

        monkeypatch.setattr(subprocess, "run", agent)
        monkeypatch.setattr(remediate, "observe", lambda lc, since, **kw: window(next(samples)))
        args = types.SimpleNamespace(model="stub", rounds=len(plans), skills="", max_steps=50,
                                     tag="offline", frame="prod", verify_each=verify_each)
        assert hl.run(scenario, args) == status
        assert list(samples) == []
        result = tmp_path / "results" / "holmes_loop" / "offline" / "BH01.json"
        assert not sim.injector
        if status != 2:
            assert sim.state == lifecycle.BoutiqueLifecycle(sim, "/lab/k8s")._baseline()
        return json.loads(result.read_text(encoding="utf-8")), prompts

    return run, sim


def test_failed_first_round_cannot_inflate_the_second_round_improvement(lab):
    run, _ = lab
    # The second action looks great vs 90% (failed trial) or 60% (initial), not vs 30% after undo.
    result, prompts = run([[CPU], [SECOND]], [60, 90, 90, 30, 25, 25, 32])
    one, two = result["rounds"]
    assert one["observation"]["slow_180ms"] == 90
    assert one["after_rollback"] == one["effective_observation"] == two["before"] == window(30)
    assert two["kept"] is False and two["effective_observation"] == window(32)
    assert "撤销后重新测量" in prompts[1] and "30.0%" in prompts[1].split("当前用户侧情况：")[1]
    assert result["outcome"] == "rounds_exhausted"


def test_sequential_trials_keep_the_first_and_restore_the_second(lab):
    run, _ = lab
    result, prompts = run([[CPU, SECOND], []], [80, 35, 32, 34, 36], verify_each=True)
    first, second = result["rounds"][0]["trials"]
    assert first["action_numbers"] == [1] and first["kept"]
    assert second["action_numbers"] == [2] and not second["kept"]
    assert second["before"] == window(35) and second["effective_observation"] == window(36)
    assert len(second["undone"]) == 1 and "cartservice" in second["undone"][0]
    assert result["rounds"][0]["kept"] is None
    assert "按顺序逐项验证" in prompts[1] and "操作 1" in prompts[1] and "操作 2" in prompts[1]


def test_batch_does_not_attribute_effects_to_individual_changes(lab):
    run, _ = lab
    result, prompts = run([[CPU, SECOND], []], [80, 70, 30])
    trial, = result["rounds"][0]["trials"]
    assert trial["action_numbers"] == [1, 2] and trial["observation_first"] == window(70)
    assert trial["kept"] and "无法判断每项操作的单独贡献" in prompts[1]


def test_recovered_after_undo_is_never_credited_to_the_action(lab):
    run, sim = lab
    result, prompts = run([[CPU, SECOND], []], [80, 85, 84, 0], verify_each=True)
    assert result["outcome"] == "resolved_without_verified_fix"
    assert len(prompts) == 1 and not result["rounds"][0]["kept"]
    assert not any("set resources deployment/cartservice" in cmd for cmd in sim.calls)


def test_rejections_and_six_action_limit_never_count_as_progress(lab):
    run, sim = lab
    bad = {"op": "restart", "deployment": "loadgenerator"}
    result, _ = run([[bad] * 6 + [CPU], []], [80], verify_each=True)
    rnd = result["rounds"][0]
    assert rnd["decision"] == "all_rejected" and not rnd["trials"]
    assert "最多" in rnd["actions"][-1]["result"] and rnd["effective_observation"] == window(80)
    assert not any("set resources deployment/frontend" in cmd for cmd in sim.calls)


def test_unchanged_configuration_does_not_earn_credit(lab):
    run, sim = lab
    same = dict(CPU, cpu=sim.state["Deployment", "frontend"]["cpu_limit"])
    result, _ = run([[same]], [80])
    assert result["rounds"][0]["decision"] == "unchanged"


def test_failed_agent_with_valid_json_cannot_authorize_writes(lab):
    run, sim = lab
    result, _ = run([[CPU]], [80], code=7, status=1)
    assert result["outcome"] == "agent_error"
    assert not any("set resources deployment/frontend" in cmd for cmd in sim.calls)


@pytest.mark.parametrize("plan", [
    {"error": "failed", "actions": [CPU]},
    {"record_only": True, "actions": [CPU]},
    {"refusal": "declined", "actions": [CPU]},
    {"metadata": {"finish_reason": "length"}, "actions": [CPU]},
    {"actions": [CPU, dict(SECOND, function_call={"name": "pending"})]},
    {"actions": [CPU, dict(SECOND, tool_calls=[{}])]},
    {"actions": [CPU, dict(SECOND, error={"reason": "incomplete"})]},
    {"actions": [CPU, dict(SECOND, service="frontend")]},
    {"finish_reason": "length", "actions": [CPU]},
    {"actions": [CPU, dict(SECOND, finish_reason="tool_calls")]},
    {"namespace": "other", "actions": [CPU]},
    {"actions": [CPU, dict(SECOND, namespace="other")]},
    {"explanation": "\ud83d", "actions": [CPU]},
])
@pytest.mark.parametrize("verify_each", [False, True])
def test_ambiguous_plan_stops_before_any_trial_or_new_call(lab, monkeypatch, plan, verify_each):
    run, _ = lab
    monkeypatch.setattr(hl, "verify_actions", lambda *args: pytest.fail("untrusted plan reached execution"))
    answer = "```json\n" + json.dumps(plan) + "\n```"
    result, prompts = run([answer, [SECOND]], [80], verify_each=verify_each)
    assert len(prompts) == 1 and result["total_tokens"] == 20
    assert result["outcome"] == "no_plan"
    rnd, = result["rounds"]
    assert rnd["plan"] is None and rnd["plan_error"] and not rnd["actions"]


@pytest.mark.parametrize("marker", [True, 0, 0.0, 1, [], {}, " ", "false", "0"])
def test_ambiguous_error_markers_are_not_silently_cleared(marker):
    for plan in ({"actions": [CPU], "error": marker}, {"actions": [dict(CPU, error=marker)]}):
        decision, error = hl._actionable_plan(json.dumps(plan))
        assert decision is None and "error" in error


@pytest.mark.parametrize("marker", [None, False, ""])
def test_explicit_no_error_does_not_require_additional_fields(marker):
    plan = {"error": marker, "actions": [dict(CPU, error=marker, namespace="boutique")]}
    assert hl._actionable_plan(json.dumps(plan)) == (plan, "")


@pytest.mark.parametrize("tail", [
    '```json\n{"actions": [}\n```',
    '```json\n{"actions": []',
    '```json\n{"actions": [], "actions": []}\n```',
    "不执行任何操作。",
])
def test_an_example_is_never_used_as_an_action_plan(lab, tail):
    run, sim = lab
    example = "```json\n" + json.dumps({"actions": [CPU]}) + "\n```"
    result, _ = run([example + "\n" + tail], [80])
    assert result["outcome"] == "no_plan" and result["rounds"][0]["plan_error"]
    assert not any("set resources deployment/frontend" in cmd for cmd in sim.calls)


def test_only_the_final_fenced_plan_counts():
    example = "```json\n" + json.dumps({"actions": [CPU]}) + "\n```"
    assert hl._actionable_plan(example + '\n```json\n{"actions": []}\n```\n') == ({"actions": []}, "")


def test_rollout_failure_cancels_the_remaining_commands(monkeypatch, lab):
    run, sim = lab
    execute = sim.run
    failed = False

    def fail_once(args, timeout=30):
        nonlocal failed
        if not failed and "rollout" in args and "deployment/frontend" in args and sim.state["Deployment", "frontend"]["cpu_limit"] == "1":
            failed = True
            return KubeResult(False, "", "timeout", 1)
        return execute(args, timeout)

    monkeypatch.setattr(sim, "run", fail_once)
    result, _ = run([[CPU, SECOND], []], [80, 77])
    rnd = result["rounds"][0]
    assert rnd["decision"] == "execution_failed" and rnd["after_rollback"] == window(77)
    assert rnd["action_numbers"] == [1]
    assert not rnd["actions"][0]["ok"] and not rnd["actions"][1]["accepted"]
    assert not any("set resources deployment/cartservice" in c for c in sim.calls)


@pytest.mark.parametrize("failure", ["missing_state", "failed_restore", "no_logs"])
def test_uncertain_baseline_stops_the_batch_and_still_resets(monkeypatch, lab, failure):
    run, sim = lab
    windows = [80, 70, 60]
    if failure == "missing_state":
        monkeypatch.setattr(remediate, "snapshot", lambda lc: {})
        windows = [80]
    elif failure == "failed_restore":
        restore = remediate.restore_to
        monkeypatch.setattr(remediate, "restore_to", lambda lc, wanted: restore(lc, wanted) if wanted == lc._baseline() else [])
    else:
        windows.append(None)
    result, prompts = run([[CPU], [SECOND]], windows, status=3)
    assert result["outcome"] == "verification_error" and len(prompts) == 1 and "reset_error" not in result
    assert not any("set resources deployment/cartservice" in c for c in sim.calls)


def test_log_collection_and_restore_exceptions_do_not_skip_scenario_cleanup(monkeypatch, lab):
    run, sim = lab
    execute = sim.run

    def fail_diagnostic(args, timeout=30):
        if "logs" in args and "--tail=40" in args:
            raise TimeoutError()
        return execute(args, timeout)

    monkeypatch.setattr(sim, "run", fail_diagnostic)
    # No agent mutation here, so the scenario can fully recover even when the first cleanup path fails.
    restore = remediate.restore_baseline
    calls = 0

    def fail_final(lc):
        nonlocal calls
        calls += 1
        if calls == 2:
            raise OSError()
        return restore(lc)

    monkeypatch.setattr(remediate, "restore_baseline", fail_final)
    result, _ = run([[]], [80], status=2)
    assert result["injector_log_error"] == "TimeoutError" and result["restore_error"] == "OSError"
    assert "reset_error" not in result and sim.state == lifecycle.BoutiqueLifecycle(sim, "/lab/k8s")._baseline()


@pytest.mark.parametrize("opener", ["```text", "```json", "````markdown", "~~~example", "~~~", "{"])
@pytest.mark.parametrize("verify_each", [False, True])
def test_example_inside_open_fence_cannot_authorize_action(lab, monkeypatch, opener, verify_each):
    run, _ = lab
    monkeypatch.setattr(hl, "verify_actions", lambda *args: pytest.fail("nested example reached execution"))
    answer = opener + "\n```json\n" + json.dumps({"actions": [CPU]}) + "\n```"
    result, prompts = run([answer, [SECOND]], [80], verify_each=verify_each)
    assert len(prompts) == 1 and result["total_tokens"] == 20
    assert result["outcome"] == "no_plan" and result["rounds"][0]["plan"] is None


@pytest.mark.parametrize("header", ["```JSON", "```Json", "example ```json", "````json", "~~~json"])
def test_only_standalone_lowercase_marker_allowed_for_fenced_actions(header):
    assert hl._actionable_plan(header + '\n{"actions": []}\n```')[0] is None


def test_explicit_final_action_after_complete_markdown_example():
    text = "~~~example\n```json\n{}\n```\n~~~\n```json\n" + json.dumps({"actions": [CPU]}) + "\n```"
    assert hl._actionable_plan(text) == ({"actions": [CPU]}, "")
