"""Check each opt-in through the public registry, matrix and costed CLI paths."""

import json
from types import SimpleNamespace

import pytest
from sop_policy_replay import ARMS_FOR, collect
from test_dry_run_script import load_script

from triage import runner
from triage.agents import ARMS
from triage.budget import Budget
from triage.experiments import overfit
from triage.llm import ChatResult, FakeLLM

FLAGS = {
    "code-startup": {"recover_startup"},
    "code-redis-review": {"review_redis_auth"},
    "code-redis-read": {"review_redis_auth", "read_redis_peer"},
    "code-api-service": {"recover_api_service"},
}
SCENE = {
    "id": "R07",
    "split": "dev",
    "symptom": "synthetic",
    "answer": {"status": "no_fault_found", "cause_category": "no_fault"},
}


@pytest.mark.parametrize("name", ["code", *FLAGS])
def test_registered_name_selects_only_the_requested_review(name):
    actor = ARMS[name](FakeLLM([]), sop_extra="extra")
    assert ARMS[name].uses_llm and actor.name == name
    description = actor.describe()
    assert description == {
        "arm": name,
        "llm": {"model": "fake"},
        "sop_extra_chars": 5,
        **dict.fromkeys(FLAGS.get(name, ()), True),
    }


def test_review_is_reached_in_the_production_diagnosis_function():
    results = collect()
    assert len(results["tracked"]) == 7
    assert set(results["registered"]) == {"rule", "text", "code", *FLAGS}
    rows = results["runs"]
    assert rows["selector"]["code-api-service"][:3] == ["root_cause_found", "service_misconfigured", "api"]
    assert rows["startup"]["code-startup"][:3] == ["root_cause_found", "wrong_command", "worker"]
    assert rows["route_unknown"]["code-api-service"][0] == "undetermined"
    assert rows["both_seen"]["code-redis-review"][0] == "undetermined"
    assert rows["one_hidden"]["code-redis-review"] == rows["one_hidden"]["code"]
    assert rows["one_hidden"]["code-redis-read"][0] == "undetermined"
    for case, variants in ARMS_FOR.items():
        assert set(rows[case]) == set(variants)
        for name in variants:
            base = rows[case]["code"]
            actual = rows[case][name]
            assert actual[3] == base[3]
            extra = int(case == "one_hidden" and name == "code-redis-read")
            assert actual[4:] == [n + extra for n in base[4:]]
            if case in ("missing_owner", "direct_pod", "startup_gap"):
                assert actual == base


@pytest.mark.parametrize("name", list(FLAGS))
def test_model_limit_is_not_bypassed_by_new_name(name, monkeypatch, tmp_path):
    mod = load_script(tmp_path)
    monkeypatch.setattr(mod, "load_scenarios", lambda **kw: [SCENE])
    monkeypatch.setattr(mod, "LLMClient", lambda **kw: pytest.fail("unexpected client"))
    monkeypatch.setattr("sys.argv", ["dry_run_llm.py", "--max-cost", "0", "--arms", name, "--scenario", "R07"])
    assert mod.main() == 1
    assert not (tmp_path / "results").exists()


def _model(count, preflight=False):
    pre = [ChatResult("ok"), ChatResult("", [{"name": "ping", "id": "first", "arguments": {"x": "hello"}}])]
    return FakeLLM((pre if preflight else []) + [ChatResult('{"decision":"no_fault"}') for _ in range(count)])


def test_no_argument_changes_on_public_run(monkeypatch, tmp_path):
    monkeypatch.setattr(runner, "load_dotenv", lambda: None)
    monkeypatch.setattr(runner, "load_scenarios", lambda **kw: [SCENE])
    monkeypatch.setattr(runner, "lifecycle", lambda: object())
    monkeypatch.setattr(runner, "_diag_kubeconfig", lambda: "unused")
    monkeypatch.setattr(runner, "KubectlRunner", lambda **kw: object())
    monkeypatch.setattr(runner, "LLMClient", lambda: _model(0))
    seen = []
    monkeypatch.setattr(runner, "run_matrix", lambda **kw: seen.append(kw["arms"]) or 0)
    assert runner.main(["run", "--out", str(tmp_path / "trial.jsonl")]) == 0
    assert runner.main(["run", "--arms", ", ".join(FLAGS)]) == 0
    assert seen == [["rule", "text", "code"], list(FLAGS)]


@pytest.mark.parametrize(
    "args", [["--arms", "bad"], ["--arms", "code,code"], ["--arms", "code, "], ["--reps", "0"]]
)
def test_invalid_selection_stops_before_setup(monkeypatch, args):
    monkeypatch.setattr(runner, "load_dotenv", lambda: None)
    monkeypatch.setattr(
        runner, "load_scenarios", lambda **kw: pytest.fail("must reject before reading scenarios")
    )
    with pytest.raises(SystemExit):
        runner.main(["run", *args])


def _records(path):
    return [json.loads(line) for line in path.read_text(encoding="utf8").splitlines()]


def test_dry_run_preserves_arm_names_after_preflight(monkeypatch, tmp_path):
    mod = load_script(tmp_path)
    monkeypatch.setattr(mod, "load_scenarios", lambda **kw: [SCENE])
    monkeypatch.setattr(mod, "make_budget", Budget)
    monkeypatch.setenv("LLM_API_KEY", "offline-placeholder")
    monkeypatch.setattr(mod, "LLMClient", lambda **kw: _model(4, True))
    monkeypatch.setattr("sys.argv", ["dry_run_llm.py", "--arms", ",".join(FLAGS), "--scenario", "R07"])
    assert mod.main() == 0
    [path] = (tmp_path / "results").glob("*.jsonl")
    rows = _records(path)
    assert [r["arm"] for r in rows] == [r["agent"]["arm"] for r in rows] == list(FLAGS)
    assert all(r["grade"]["correct"] for r in rows)


def test_overfit_runs_keep_variants_separate_and_record_each_dose(monkeypatch, tmp_path):
    path = tmp_path / "rows.jsonl"
    monkeypatch.setattr(runner, "load_dotenv", lambda: None)
    monkeypatch.setattr(runner, "make_budget", Budget)
    monkeypatch.setattr(overfit, "_scenarios", lambda *args: [SCENE])
    monkeypatch.setattr(overfit, "dose_extras", lambda *args: {0: (None, []), 1: ("one", ["note"])})
    args = SimpleNamespace(
        backend="fake",
        doses="0,1",
        arms=", ".join(FLAGS),
        sets="dev",
        kinds=None,
        reps=1,
        seed=7,
        max_cost=2,
        out=str(path),
        llm_factory=lambda: _model(8),
    )
    assert overfit.run(args) == 0
    rows = _records(path)
    assert [r["arm"] for r in rows] == list(FLAGS) * 2
    assert [r["agent"]["sop_extra_chars"] for r in rows] == [0] * 4 + [3] * 4
    report = overfit.render_dose_report(rows)
    assert "完整配对 4 组" in report and all(f"| {name} | 1 |" in report for name in FLAGS)
