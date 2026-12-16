"""Exercise the loop's real monitor on fixed in-memory replies, with no cluster or agent."""

import json
import re
from types import SimpleNamespace

import pytest
import test_recovery_baseline
from test_route_snapshot import done

from scripts import holmes_loop as loop
from triage import remediate, route_snapshot
from triage.kube import KubeResult

baseline_lab = test_recovery_baseline.lab


def _body(slow_on=None, *, incomplete=False):
    rows = [done("a", "POST /cart/checkout"), done("b", "POST /cart/checkout")]
    for i in range(48):
        route = "GET /" if i % 2 else "GET /cart"
        rows.append(done(i, route, 180 if route == slow_on and i < 8 else 15))
    if incomplete:
        del rows[-1]["timestamp"]
    return "\n".join(map(json.dumps, rows))


@pytest.fixture
def cli(monkeypatch, tmp_path):
    scenario = {"id": "SYN", "app": "boutique", "symptom": "synthetic"}
    monitor = remediate.observe

    def observe(lc, since, **kw):
        return monitor(lc, since, **{**kw, "min_seconds": 0, "max_seconds": 0})

    def skip(*args, **kwargs):
        pass

    monkeypatch.setattr(loop, "REPO", tmp_path)
    monkeypatch.setattr(loop, "load_dotenv", skip)
    monkeypatch.setattr(loop, "load_scenarios", lambda **kw: [scenario])
    monkeypatch.setattr(loop, "cfg", skip)
    monkeypatch.setattr(loop, "path_cfg", skip)
    monkeypatch.setattr(loop, "KubectlRunner", skip)
    monkeypatch.setattr(loop, "holmes_env", lambda _: {})
    monkeypatch.setattr(loop, "time", SimpleNamespace(sleep=skip))
    monkeypatch.setattr(loop, "now_iso", lambda: "now")
    monkeypatch.setattr(loop, "_snapshot", lambda lc: {"frontend": 1})
    monkeypatch.setattr(remediate, "observe", observe)
    for name in ("recover", "restore_baseline", "restore_to"):
        monkeypatch.setattr(remediate, name, skip)
    monkeypatch.setattr(
        remediate,
        "apply_actions",
        lambda lc, actions: [
            {"action": a, "accepted": True, "ok": True, "result": "synthetic"} for a in actions
        ],
    )

    def run(*bodies, enabled=True, deployment="frontend"):
        commands, prompts = [], []
        samples = iter(bodies)

        def command(args, timeout):
            commands.append(args)
            if args[1:3] == ["boutique", "logs"]:
                return KubeResult(True, next(samples))
            assert args[1:3] in (["boutique", "rollout"], ["infra-tools", "logs"])
            return KubeResult(True, "")

        def agent(cmd, env, out):
            prompts.append(cmd[2])
            plan = {"actions": [{"op": "restart", "deployment": deployment}]}
            return {"wall_s": 1, "exit": 0, "result": json.dumps(plan)}

        lc = SimpleNamespace(
            ns="boutique",
            confirm_since="start",
            _run=command,
            verify_healthy=skip,
            inject=skip,
            confirm=skip,
            reset=skip,
        )
        monkeypatch.setattr(loop, "make_lifecycle", lambda *_: lc)
        monkeypatch.setattr(loop, "invoke_holmes", agent)
        argv = ["holmes_loop.py", "SYN", "--model", "offline", "--rounds", "2"]
        monkeypatch.setattr(loop.sys, "argv", argv + (["--repair-route-counts"] if enabled else []))
        assert loop.main() == 0 and not list(samples)
        record = json.loads((tmp_path / "results/holmes_loop/loop/SYN.json").read_bytes())
        return record, prompts, commands

    return run


def _polls(record):
    receipt = record.pop("repair_routes")
    assert set(receipt) == {"version", "polls"} and receipt["version"] == 1
    assert "private-" not in json.dumps(receipt)
    for item in receipt["polls"].values():
        assert set(item) == {"snapshot", "sha256"} and re.fullmatch("[0-9a-f]{64}", item["sha256"])
    return {key: item["snapshot"] for key, item in receipt["polls"].items()}


def test_capture_does_not_change_the_prompt_reads_or_decisions(cli):
    home, cart = _body("GET /"), _body("GET /cart")
    samples = (home, home, cart, cart, _body())
    original, prompts, commands = cli(*samples, enabled=False)
    record, observed_prompts, observed_commands = cli(*samples)
    tables = _polls(record)
    assert "repair_routes" not in original and record == original
    assert len(prompts) == 2 and (prompts, commands) == (observed_prompts, observed_commands)
    assert set(tables) == {"initial", "r1.t1.first", "r1.t1.retest", "r1.t1.rollback", "r2.t1.first"}
    first, second = record["rounds"]
    assert first["observation_first"] == first["observation"] == second["before"]
    assert tables["initial"] == tables["r1.t1.first"]
    assert tables["r1.t1.retest"] == tables["r1.t1.rollback"]
    for phase, expected in (("first", (4, 0)), ("retest", (0, 4))):
        table = tables[f"r1.t1.{phase}"]
        assert route_snapshot.validate(first["observation"], table)
        assert tuple(table["routes"][route]["ge180"] for route in ("GET /", "GET /cart")) == expected
    assert route_snapshot.validate(second["observation"], tables["r2.t1.first"])


@pytest.mark.parametrize("missing", ["timestamp", "exception"])
def test_optional_capture_failure_is_local_to_one_poll(cli, monkeypatch, missing):
    capture = route_snapshot.capture

    def fail_initial(stats, rows, body):
        if stats["since"] == "start":
            raise RuntimeError("private-capture-error")
        return capture(stats, rows, body)

    if missing == "exception":
        monkeypatch.setattr(route_snapshot, "capture", fail_initial)
    record, prompts, _ = cli(_body("GET /", incomplete=missing == "timestamp"), _body())
    assert record["outcome"] == "resolved" and len(prompts) == 1
    tables = _polls(record)
    assert tables["initial"] is None and tables["r1.t1.first"] is not None


def test_all_rejected_rounds_do_not_generate_polls(cli):
    record, prompts, _ = cli(_body("GET /"), deployment="loadgenerator")
    assert len(prompts) == 2 and all(r["decision"] == "all_rejected" for r in record["rounds"])
    assert set(_polls(record)) == {"initial"}


def test_initial_recovery_saves_the_only_poll_without_calling_the_agent(cli):
    record, prompts, _ = cli(_body())
    tables = _polls(record)
    assert not prompts and record["outcome"] == "resolved_without_verified_fix"
    assert set(tables) == {"initial"} and route_snapshot.validate(record["before"], tables["initial"])


@pytest.mark.parametrize("failed", [False, True])
def test_only_actual_observations_get_keys_even_without_a_callback(baseline_lab, failed):
    baseline_lab.args.verify_each = baseline_lab.args.repair_route_counts = True
    samples = (20, 0) if failed else (20, 8, 8, 8, 7, 0)
    status, record = baseline_lab.run(*samples, execution_error=failed, model_calls=1 if failed else 2)
    assert status == 0
    if failed:
        assert _polls(record) == {"initial": None, "r1.t1.rollback": None}
    else:
        assert record["rounds"][1]["trials"][0]["decision"] == "unchanged"
        keys = ("initial", "r1.t1.first", "r1.t2.first", "r1.t2.retest", "r1.t2.rollback", "r2.t2.first")
        assert _polls(record) == dict.fromkeys(keys)
