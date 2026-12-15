"""Synthetic launcher contracts. Stop at the process boundary without opening a cluster or model."""
import os
import subprocess
import sys
from types import SimpleNamespace

import pytest

from scripts import holmes_batch as batch, holmes_loop as loop, holmes_pilot as pilot, holmes_server as server

KEY = "CUSTOM_SKILL_PATHS"
DEFAULT = "holmes/skills/svc-sop-v0-metrics"


class Captured(Exception):
    pass


@pytest.fixture
def launch(tmp_path, monkeypatch):
    def noop(*args):
        pass

    def capture(env):
        raise Captured(env)

    for name in ("a", "b", DEFAULT):
        (tmp_path / name).mkdir(parents=True)
    (tmp_path / "holmes/config.yaml").write_text("toolsets: {skills: {enabled: true}}\n")
    marker = tmp_path / "empty"
    marker.touch()
    monkeypatch.setattr(os, "environ", {KEY: "inherited", "ENABLED_PROMPTS": "files,time_skills"})
    scenarios = [{"id": "example", "app": "boutique", "symptom": "synthetic", "pool": "learn"}]
    for module in (pilot, loop, server):
        monkeypatch.setattr(module, "REPO", tmp_path)
        monkeypatch.setattr(module, "cfg", lambda key, default=None: default or "unused")
        monkeypatch.setattr(module, "load_dotenv", noop)
    for module in (pilot, loop):
        monkeypatch.setattr(module, "path_cfg", lambda *args: "unused")
        monkeypatch.setattr(module, "load_scenarios", lambda **kw: scenarios)
    monkeypatch.setattr(batch, "REPO", tmp_path)
    monkeypatch.setattr(server, "CONFIG_DIR", tmp_path / "server")
    monkeypatch.setattr(os, "execve", lambda file, argv, env: capture(env))
    monkeypatch.setattr(loop, "run", lambda sc, args: capture(loop.holmes_env(args.skills)))
    monkeypatch.setattr(pilot, "OUT", tmp_path)
    monkeypatch.setattr(pilot, "KubectlRunner", lambda **kw: object())
    monkeypatch.setattr(pilot, "make_lifecycle", lambda *args: SimpleNamespace(
        ns="example", confirm_since="", verify_healthy=noop, inject=noop, confirm=noop, reset=noop,
    ))
    monkeypatch.setattr(pilot.remediate, "observe", lambda *args, **kw: {"requests": 0, "seconds": 45})
    monkeypatch.setattr(pilot, "HOLMES", "offline-holmes")

    def offline(cmd, **kw):
        if cmd[0] == sys.executable:
            monkeypatch.setattr(sys, "argv", cmd[1:])
            pilot.main()
            pytest.fail("pilot did not reach the process boundary")
        assert cmd[:2] == ["offline-holmes", "ask"]
        capture(kw["env"])

    monkeypatch.setattr(subprocess, "run", offline)
    return scenarios, marker


@pytest.mark.parametrize("module", [pilot, loop, server])
@pytest.mark.parametrize("skills", [None, "", "a,b"])
def test_skill_selection_does_not_change_the_parent_or_disable_builtin_skills(module, skills, launch, monkeypatch, tmp_path):
    _, marker = launch
    args = ["--kubeconfig", str(marker), "--metrics-token", ""] if module is server else ["example"]
    if skills is not None:
        args.extend(["--skills", skills])
    monkeypatch.setattr(sys, "argv", ["offline", *args])
    with pytest.raises(Captured) as called:
        module.main()
    env, = called.value.args
    assert os.environ[KEY] == "inherited"
    assert "time_skills" in env["ENABLED_PROMPTS"].split(",")
    if skills == "":
        assert KEY not in env
    elif skills is None:
        assert env[KEY] == (str(tmp_path / DEFAULT) if module is server else "inherited")
    else:
        assert env[KEY] == f"{tmp_path / 'a'},{tmp_path / 'b'}"


@pytest.mark.parametrize("fields", [
    {"split": "holdout"},
    {"split": "holdout", "bank": 2, "pool": "learn"},
    {"bank": 3, "pool": "test"},
    {"bank": 4, "pool": "test"},
])
def test_pilot_refuses_protected_inputs_before_constructing_admin_and_batch_forwards_opt_in(
    fields, launch, monkeypatch, tmp_path,
):
    scenarios, _ = launch
    scenarios[0].update(fields)
    starts = []
    monkeypatch.setattr(pilot, "KubectlRunner", lambda **kw: starts.append(1))
    monkeypatch.setattr(sys, "argv", ["pilot", "example"])
    with pytest.raises(SystemExit, match="--allow-test"):
        pilot.main()
    assert not starts
    with pytest.raises(Captured) as called:
        batch.run_one("example", tmp_path / "answer.json", 25, [], allow_test=True)
    assert starts == [1] and KEY not in called.value.args[0]


@pytest.mark.parametrize(("fields", "message"), [
    ({"split": "holdout"}, "holdout"),
    ({"bank": 3, "pool": "test"}, "test scenario"),
    ({"bank": 4, "pool": "test"}, "test scenario"),
    ({"app": "other"}, "Online Boutique"),
])
def test_loop_checks_the_entire_plan_before_the_first_scenario(fields, message, launch, monkeypatch):
    scenarios, _ = launch
    scenarios.append({**scenarios[0], "id": "other", **fields})
    monkeypatch.setattr(sys, "argv", ["loop", "example,other"])
    with pytest.raises(SystemExit, match=message):
        loop.main()
