"""Arm D's material: the engineer's fix, one operation at a time, on a simulated cluster (no kubectl, no model, no waiting)."""
import importlib.util
import json
import sys
from unittest.mock import Mock

import pytest
import yaml

from triage import lifecycle, remediate
from triage.lifecycle import REPO

sys.path.insert(0, str(REPO / "scripts"))
sys.path.insert(0, str(REPO / "tests"))
import fix_records as fr  # noqa: E402
from test_loop_e2e import Sim  # noqa: E402


def reflect_module():
    spec = importlib.util.spec_from_file_location("reflect", REPO / "boutique" / "reflect.py")
    rf = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(rf)
    return rf


def test_every_learning_scenario_has_a_describable_fix_and_the_node_comes_last():
    HARD = {s["id"]: s for s in yaml.safe_load((REPO / "scenarios" / "boutique_hard.yaml").read_text(encoding="utf-8"))["scenarios"]}
    for sid, sc in HARD.items():
        steps = fr.fix_steps(sc)
        assert len(steps) == len([s for s in sc["reset"] if "kubectl" in s]) >= 1, sid
        texts = [fr.describe_step([str(x) for x in s["kubectl"]], sc) for s in steps]
        node = [i for i, t in enumerate(texts) if "tc 规则" in t]
        assert node in ([], [len(texts) - 1]), sid
        for t in texts:   # the operation, not the diagnosis: no old value, no fault parameters, nothing about the lab
            for leak in ("netem", "delay", "loss", "injector", "延迟", "丢包", "注入", "应为", "原来"):
                assert leak not in t, (sid, t)
    assert fr.netem_targets(HARD["BH04"]) == ["productcatalogservice", "redis-cart"] and fr.netem_targets(HARD["BH07"]) == []
    one = [fr.describe_step([str(x) for x in s["kubectl"]], HARD["BH15"]) for s in fr.fix_steps(HARD["BH15"])]
    assert one == ["把 Deployment adservice 的副本数设为 1", "把 Deployment checkoutservice 的环境变量 CART_SERVICE_ADDR 设为 cartservice:7070（Pod 随之滚动更新）",
                   "在节点上清除了 productcatalogservice 的 Pod 对应 veth 网卡上的 tc 规则（恢复为默认队列）"]
    assert "删除了 Deployment cartservice 的环境变量 RELEASE_TAG" in fr.describe_step([str(x) for x in fr.fix_steps(HARD["BH08"])[0]["kubectl"]], HARD["BH08"])
    assert fr.describe_step([str(x) for x in fr.fix_steps(HARD["BH10"])[1]["kubectl"]], HARD["BH10"]) == "把 Service cartservice 第一个端口的 targetPort 设为 7070"


def test_fix_record_end_to_end_on_a_simulated_cluster(tmp_path, monkeypatch):
    # This test disables dotenv and must run even as the first test in an empty environment.
    monkeypatch.setenv("ADMIN_CONTEXT", "offline")
    monkeypatch.setenv("ADMIN_KUBECONFIG", str(tmp_path / "unused"))
    monkeypatch.setenv("LAB_K8S_DIR", str(tmp_path))
    sim = Sim()
    observe = remediate.observe
    monkeypatch.setattr(remediate, "observe", lambda lc, since, **kw: observe(lc, since, **{**kw, "sleep": lambda s: None, "min_seconds": 0}))
    monkeypatch.setattr(fr.time, "sleep", lambda s: None)
    monkeypatch.setattr(lifecycle.time, "sleep", lambda s: None)
    monkeypatch.setattr(fr, "KubectlRunner", lambda **kw: sim)
    monkeypatch.setattr(fr, "REPO", tmp_path)
    monkeypatch.setattr(fr, "load_dotenv", lambda: None)
    monkeypatch.setattr(fr, "netem_targets", lambda sc: ["currencyservice"])
    monkeypatch.setattr(sys, "argv", ["fix_records.py", "BH01", "--tag", "dry"])
    assert fr.main() == 0
    r = json.loads((tmp_path / "results" / "fix_records" / "dry" / "BH01.json").read_text(encoding="utf-8"))
    assert r["outcome"] == "resolved" and r["before"]["checkout_failed"] > 0 and r["before"]["share_slow"] == 1.0
    env, node = r["steps"]
    # the address fix ends the failed orders and leaves the latency; clearing the node's rule ends the latency
    assert "PAYMENT_SERVICE_ADDR 设为 paymentservice:50051" in env["operation"] and env["improved"] is True
    assert env["observation"]["checkout_failed"] == 0 and env["observation"]["share_slow"] == 1.0 and not env["observation"]["resolved"]
    assert "tc 规则" in node["operation"] and node["observation"]["resolved"] and node["improved"] is True
    assert sim.state == lifecycle.BoutiqueLifecycle(sim, "/lab/k8s")._baseline() and not sim.injector and "reset_error" not in r
    # the same record as the reflecting model sees it
    rf = reflect_module()
    agent = {"before": r["before"], "rounds": [
        {"round": 1, "answer": "货币服务每次调用约 200ms", "plan": {"root_causes": [{"object": "currencyservice", "cause": "CPU 限流"}], "explanation": "调高上限", "expect": "降到 0",
                                                          "actions": [{"op": "set_cpu_limit", "deployment": "currencyservice", "cpu": "1"}]},
         "actions": [{"action": {"op": "set_cpu_limit", "deployment": "currencyservice", "cpu": "1"}, "result": "ok"}], "observation": r["before"], "kept": False},
        {"round": 2, "answer": "第二轮才想到网络", "plan": {"root_causes": [{"object": "currencyservice", "cause": "网络路径延迟"}], "actions": []}, "actions": []}]}
    d = rf.material(agent, "页面变慢", "D", fix=r)
    for part in ("agent 的一次性诊断", "CPU 限流", "建议的修复", "值班工程师实际做的操作", "1. 把 Deployment checkoutservice", "2. 在节点上清除了 currencyservice", "用户侧已恢复正常"):
        assert part in d, part
    for leak in ("网络路径延迟", "第二轮", "改动已撤销", "预期：", "50052", "应为", "网络被加了"):
        assert leak not in d, leak
    assert "已证实" in rf.ENGINEER and "没有写原因" in rf.ENGINEER


def test_a_cpu_change_is_logged_as_what_was_set():
    args = ["-n", "{ns}", "set", "resources", "deployment/redis-cart", "--limits=cpu=125m", "--requests=cpu=70m"]
    text = fr.describe_step(args, {})
    assert text == "把 Deployment redis-cart 的 CPU 上限设为 125m、CPU 请求设为 70m（Pod 随之滚动更新）" and "3m" not in text


def window(slow):
    return {"requests": 40, "seconds": 60, "slow_180ms": slow, "share_slow": slow / 40,
            "p50_ms": 10, "p90_ms": 200 if slow >= 4 else 10, "p99_ms": 200 if slow else 10,
            "http_500": 0, "checkout_attempts": 2, "checkout_failed": 0, "checkout_p50_ms": 10,
            "resolved": slow == 0}


@pytest.fixture
def synthetic_fix(tmp_path, monkeypatch):
    sc = {"id": "demo", "app": "boutique", "pool": "learn", "symptom": "slow",
          "reset": [{"kubectl": ["scale", "deployment/frontend", "--replicas=1"]}]}
    lc = Mock(ns="boutique", confirm_since="start")
    lc._render.side_effect = str
    monkeypatch.setattr(fr, "REPO", tmp_path)
    monkeypatch.setattr(fr, "path_cfg", lambda *_: "offline")
    monkeypatch.setattr(fr, "cfg", lambda *_: "offline")
    monkeypatch.setattr(fr, "KubectlRunner", lambda **kw: None)
    monkeypatch.setattr(fr, "make_lifecycle", lambda *_: lc)
    monkeypatch.setattr(fr.time, "sleep", lambda _: None)
    monkeypatch.setattr(remediate, "recover", lambda _: [])

    def run(*windows, reset_error=None, restore_error=None, steps=1, rollout_ok=True):
        lc._run.return_value.ok = rollout_ok
        lc.reset_mock()
        sc["reset"] = sc["reset"][:1] * steps
        lc.reset.side_effect = reset_error
        restore = Mock(return_value=["cleanup"], side_effect=restore_error)
        monkeypatch.setattr(remediate, "restore_baseline", restore)
        observe = Mock(side_effect=windows)
        monkeypatch.setattr(remediate, "observe", observe)
        status = fr.run(sc, "offline")
        assert status == (2 if reset_error or restore_error else 0)
        assert observe.call_count == len(windows)
        restore.assert_called_once_with(lc)
        lc.reset.assert_called_once()
        path = tmp_path / "results" / "fix_records" / "offline" / "demo.json"
        record = json.loads(path.read_text(encoding="utf-8"))
        assert lc._kubectl_step.call_count == len(record["steps"])
        if len(windows) == 1:
            lc._kubectl_step.assert_not_called()
            lc._run.assert_not_called()
        if restore_error:
            assert record["restore_error"] == type(restore_error).__name__ and "restored" not in record
        else:
            assert record["restored"] == ["cleanup"]
        assert record.get("reset_error") == ((str(reset_error) or "RuntimeError") if reset_error else None)
        return record

    return run


@pytest.mark.parametrize("reset_error", [None, RuntimeError("reset failed")])
def test_initial_recovery_is_never_a_verified_fix(synthetic_fix, reset_error):
    record = synthetic_fix(window(0), reset_error=reset_error)
    assert record["before"]["resolved"] is True and record["resolved"] is False
    assert record["outcome"] == "resolved_without_verified_fix"
    assert record["recovery_stage"] == "initial_observation" and record["steps"] == []


def test_initial_recovery_cannot_supply_reflection_material(synthetic_fix, tmp_path, monkeypatch):
    synthetic_fix(window(0))
    rf = reflect_module()
    monkeypatch.setattr(rf, "REPO", tmp_path)
    for folder in ("scenarios", "runs", "out"):
        (tmp_path / folder).mkdir()
    (tmp_path / "scenarios" / "boutique_hard.yaml").write_text(
        'scenarios: [{id: demo, pool: learn, symptom: slow}]', encoding="utf-8"
    )
    (tmp_path / "runs" / "demo.json").write_text("{}", encoding="utf-8")
    monkeypatch.setattr(sys, "argv", ["reflect.py", "--mode", "D", "--ids", "demo", "--runs", "runs",
                                      "--out", "out", "--fixes", "results/fix_records/offline", "--external", "ext", "--dry"])
    with pytest.raises(SystemExit, match="fix record is incomplete"):
        rf.main()
    assert not (tmp_path / "ext").exists()


@pytest.mark.parametrize("missing", [None, {}, {"requests": 40}, {**window(0), "requests": 0},
                                     {**window(0), "observation_error": "invalid_request_complete"}])
def test_missing_initial_observation_does_not_credit_a_fix(synthetic_fix, missing):
    record = synthetic_fix(missing)
    assert record["outcome"] == "verification_error" and record["resolved"] is False
    assert record["steps"] == [] and "recovery_stage" not in record


@pytest.mark.parametrize("reset_error", [None, RuntimeError("reset failed"), RuntimeError()])
def test_faulty_initial_observation_keeps_second_window_check(synthetic_fix, reset_error):
    record = synthetic_fix(window(10), window(10), window(0), reset_error=reset_error)
    step, = record["steps"]
    assert step["observation_first"] == window(10)
    assert step["improved"] and step["observation"]["resolved"]
    assert record["resolved"] is (not reset_error)
    assert record["outcome"] == ("reset_error" if reset_error else "resolved")


@pytest.mark.parametrize("reset_error", [None, RuntimeError("reset failed")])
def test_restore_failure_still_resets_and_blocks_credit(synthetic_fix, reset_error):
    record = synthetic_fix(window(10), window(0), restore_error=OSError(), reset_error=reset_error)
    assert record["resolved"] is False and record["steps"][0]["observation"]["resolved"]
    assert record["outcome"] == ("reset_error" if reset_error else "restore_error")


def test_unavailable_post_fix_window_gets_one_recheck(synthetic_fix):
    record = synthetic_fix(window(10), None, window(0))
    step, = record["steps"]
    assert step["observation_first"] is None and step["improved"] is True
    assert record["resolved"] and record["outcome"] == "resolved"


@pytest.mark.parametrize("first", [None, window(10)])
def test_bad_final_window_stops_remaining_steps(synthetic_fix, first):
    unusable = {**window(0), "observation_error": "frontend_logs_unavailable"}
    record = synthetic_fix(window(10), first, unusable, steps=3)
    step, = record["steps"]
    assert step["observation_first"] == first and step["observation"] == unusable
    assert not step["improved"] and not record["resolved"] and record["outcome"] == "verification_error"


def test_earlier_recovery_does_not_validate_later_unobserved_operations(synthetic_fix):
    record = synthetic_fix(window(10), window(0), None, {"requests": 0, "resolved": True}, steps=3)
    first, second = record["steps"]
    assert first["improved"] and not second["improved"]
    assert record["resolved"] is False and record["outcome"] == "verification_error"


def test_reruns_archive_each_prior_record_and_publish_atomically(synthetic_fix, tmp_path, monkeypatch):
    folder = tmp_path / "results" / "fix_records" / "offline"
    folder.mkdir(parents=True)
    target = folder / "demo.json"
    target.write_bytes(b"old incomplete output")
    peer = folder / "other.json"
    peer.write_bytes(b"untouched")
    publish = Mock(wraps=fr.holmes_io.write_atomic)
    monkeypatch.setattr(fr.holmes_io, "write_atomic", publish)
    synthetic_fix(window(0))
    first = target.read_bytes()
    synthetic_fix(window(10), window(0))
    archives = list(folder.glob("previous-demo-*/demo.json"))
    assert len(archives) == 2 and {p.read_bytes() for p in archives} == {b"old incomplete output", first}
    assert target.read_bytes() != first and peer.read_bytes() == b"untouched"
    assert [call.args[0] for call in publish.call_args_list] == [target, target]


def test_publication_failure_never_misattributes_prior_success(synthetic_fix, tmp_path, monkeypatch):
    synthetic_fix(window(10), window(0))
    folder = tmp_path / "results" / "fix_records" / "offline"
    monkeypatch.setattr(fr.holmes_io, "write_atomic", Mock(side_effect=OSError("disk full")))
    with pytest.raises(OSError, match="disk full"):
        synthetic_fix(window(0))
    assert not (folder / "demo.json").exists()
    old, = folder.glob("previous-demo-*/demo.json")
    assert json.loads(old.read_text(encoding="utf-8"))["resolved"] is True


def test_serialization_failure_is_fatal_and_does_not_publish_invalid_json(synthetic_fix, tmp_path):
    with pytest.raises(SystemExit, match="serialize"):
        synthetic_fix({**window(0), "extra": float("nan")})
    assert not (tmp_path / "results" / "fix_records" / "offline" / "demo.json").exists()


def test_cleanup_failure_stops_even_if_observation_also_raised(synthetic_fix):
    record = synthetic_fix(window(10), RuntimeError("poll failed"), restore_error=OSError())
    assert "poll failed" in record["error"] and record["outcome"] == "error"
    assert record["resolved"] is False


def test_unconfirmed_rollout_cannot_receive_credit_even_with_two_healthy_polls(synthetic_fix):
    result = synthetic_fix(window(10), window(0), window(0), rollout_ok=False)
    assert not result["resolved"] and result["outcome"] == "verification_error"
    [step] = result["steps"]
    assert step["rollout_failed"] and not step["improved"] and step["observation"]["resolved"]
    assert not reflect_module().repair_evidence.complete_fix(result, "demo")


@pytest.mark.parametrize("healthy", [False, True])
def test_only_consistent_measured_steps_can_be_used_as_fix_evidence(synthetic_fix, healthy):
    valid = reflect_module().repair_evidence.complete_fix
    good = synthetic_fix(window(10), window(0 if healthy else 4))
    assert valid(good, "demo") and not valid(good, "other")
    for key in ("reset_error", "restore_error", "error"):
        assert not valid({**good, key: ""}, "demo")
    assert not valid({**good, "outcome": "verification_error"}, "demo")
    assert not valid({**good, "resolved": not healthy}, "demo")
    assert not valid({**good, "before": window(0)}, "demo")
    [step] = good["steps"]
    for partial in (
        {"n": 2}, {"operation": ""}, {"observation": None}, {"observation": window(4 if healthy else 0)},
        {"observation": {**step["observation"], "traffic_scope": "unknown"}}, {"rollout_failed": ["frontend"]},
    ):
        assert not valid({**good, "steps": [{**step, **partial}]}, "demo")


def test_engineer_cannot_credit_or_continue_after_losing_an_affected_page(synthetic_fix):
    from test_page_evidence import sample

    from triage import repair_evidence

    before, gap = sample(500), sample(200, path="/")
    result = synthetic_fix(before, gap, gap, steps=2)
    assert result["outcome"] == "verification_error" and not result["resolved"]
    assert len(result["steps"]) == 1 and "missing page" in result["error"]
    result.pop("error")
    result.update(outcome="resolved", resolved=True)
    assert not repair_evidence.complete_fix(result, "demo")


def test_engineer_can_recover_a_missing_page_on_recheck(synthetic_fix):
    from test_page_evidence import sample

    from triage import repair_evidence

    before, gap, covered = sample(500), sample(200, path="/"), sample(200)
    result = synthetic_fix(before, gap, covered)
    assert result["outcome"] == "resolved" and result["resolved"]
    assert repair_evidence.complete_fix(result, "demo")
    assert "没有观察到同一路径" in "\n".join(repair_evidence.engineer_steps(result))
