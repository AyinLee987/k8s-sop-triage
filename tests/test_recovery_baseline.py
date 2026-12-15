"""No real scenario, credentials, cluster or model. All output belongs to tmp_path."""

import json
from types import SimpleNamespace

import pytest

from scripts import holmes_loop as loop


@pytest.fixture
def lab(tmp_path, monkeypatch):
    events = []
    state = {}
    configured = SimpleNamespace(
        model="synthetic",
        tag="offline",
        skills="",
        rounds=3,
        max_steps=2,
        frame="none",
        verify_each=False,
    )
    folder = tmp_path / "results" / "holmes_loop" / configured.tag
    scenario = {"id": "SYN", "app": "boutique", "symptom": "synthetic"}
    monitor = loop.remediate.observe

    def run(
        *samples,
        cleanup_error=None,
        execution_error=False,
        reply="actions",
        model_calls=0,
    ):
        polls = iter(samples)

        def mark(stage):
            events.append(stage)
            if stage == cleanup_error:
                raise RuntimeError("synthetic cleanup error")

        def command(args, timeout):
            assert args[2] in ("logs", "rollout")
            mark(args[2])
            return SimpleNamespace(ok=True, stdout="synthetic")

        lifecycle = SimpleNamespace(
            ns="boutique",
            confirm_since="start",
            _run=command,
            verify_healthy=lambda log: mark("healthy"),
            inject=lambda sc, log: mark("inject"),
            confirm=lambda sc, log: mark("confirm"),
            reset=lambda sc, log: mark("reset"),
        )

        def observe(*args, **kwargs):
            mark("observe")
            sample = next(polls)
            if isinstance(sample, dict):
                return sample
            # Two successful checkouts. At 50 total requests, one slow page
            # reaches the inclusive 2% recovery boundary.
            rows = [
                {
                    "message": "request complete",
                    "http.req.id": str(i),
                    "http.req.path": "/cart/checkout" if i < 2 else "/",
                    "http.resp.status": 200,
                    "http.resp.took_ms": 180 if 2 <= i < sample + 2 else 12,
                }
                for i in range(50)
            ]
            response = SimpleNamespace(ok=True, stdout="\n".join(map(json.dumps, rows)))
            frontend = SimpleNamespace(_run=lambda *_: response)
            return monitor(frontend, "start", min_seconds=0, max_seconds=0)

        def agent(cmd, env, out):
            mark("agent")
            assert events.count("agent") <= model_calls
            assert out.parent == folder
            actions = [
                {"op": "set_cpu_limit", "deployment": name, "cpu": "1"} for name in ("frontend", "cartservice")
            ]
            result = {"wall_s": 1, "exit": 0, "total_tokens": 19}
            if reply == "error":
                return {**result, "error": "synthetic"}
            plan = json.dumps({"actions": actions if reply == "actions" else []})
            return {**result, "result": "broken" if reply == "broken" else plan}

        def apply(lc, actions):
            [action] = actions
            mark(action["deployment"])
            state[action["deployment"]] = action["cpu"]
            return [
                {
                    "action": action,
                    "accepted": True,
                    "ok": not execution_error,
                    "result": "synthetic",
                }
            ]

        def undo(lc, snapshot):
            mark("undo")
            state.clear()
            state.update(snapshot)
            return ["synthetic undo"]

        monkeypatch.setattr(loop, "REPO", tmp_path)
        monkeypatch.setattr(loop, "cfg", lambda *_: "unused")
        monkeypatch.setattr(loop, "path_cfg", lambda *_: "unused")
        monkeypatch.setattr(loop, "KubectlRunner", lambda **kwargs: None)
        monkeypatch.setattr(loop, "make_lifecycle", lambda *_: lifecycle)
        monkeypatch.setattr(loop, "holmes_env", lambda *_: {})
        monkeypatch.setattr(loop, "time", SimpleNamespace(sleep=lambda *_: None))
        monkeypatch.setattr(loop, "now_iso", lambda: "now")
        monkeypatch.setattr(loop, "invoke_holmes", agent)
        monkeypatch.setattr(loop, "_snapshot", lambda lc: dict(state))
        monkeypatch.setattr(loop.remediate, "recover", lambda lc: mark("recover"))
        monkeypatch.setattr(loop.remediate, "observe", observe)
        monkeypatch.setattr(loop.remediate, "apply_actions", apply)
        monkeypatch.setattr(loop.remediate, "restore_to", undo)
        monkeypatch.setattr(loop.remediate, "restore_baseline", lambda lc: mark("restore"))
        status = loop.run(scenario, configured)
        assert not list(polls)
        assert events.count("agent") == model_calls
        assert events[-3:] == ["logs", "restore", "reset"]
        return status, json.loads((folder / "SYN.json").read_bytes())

    return SimpleNamespace(run=run, events=events, args=configured, folder=folder)


@pytest.mark.parametrize("verify_each", [False, True])
def test_initial_recovery_has_no_model_call_action_or_credit_and_keeps_archived_history(
    lab, verify_each, capsys
):
    lab.args.verify_each = verify_each
    lab.folder.mkdir(parents=True)
    for name in ("SYN.json", "SYN-round1.json"):
        (lab.folder / name).write_bytes(b"previous synthetic run")
    status, record = lab.run(1)
    assert status == 0
    assert lab.events == [
        "recover",
        "healthy",
        "inject",
        "confirm",
        "observe",
        "logs",
        "restore",
        "reset",
    ]
    assert record["outcome"] == "resolved_without_verified_fix"
    assert record["recovery_stage"] == "initial_observation"
    assert record["before"]["resolved"] and record["before"]["slow_180ms"] == 1
    assert record["rounds"] == [] and record["total_tokens"] == 0
    assert not list(lab.folder.glob("SYN-round*.json"))
    [archive] = lab.folder.glob("previous-SYN-*")
    for name in ("SYN.json", "SYN-round1.json"):
        assert (archive / name).read_bytes() == b"previous synthetic run"
    assert "未验证任何修复" in capsys.readouterr().out


@pytest.mark.parametrize("stage", ["restore", "reset"])
def test_initial_recovery_never_hides_cleanup_failure(lab, stage):
    status, record = lab.run(0, cleanup_error=stage)
    assert status == 2 and record[stage + "_error"]
    assert record["outcome"] == "resolved_without_verified_fix"
    assert record["rounds"] == [] and record["total_tokens"] == 0


def test_unreliable_baseline_cannot_short_circuit_as_healthy(lab):
    status, record = lab.run({"requests": 50, "resolved": True, "observation_error": "unreliable"})
    assert status == 3 and record["outcome"] == "verification_error"
    assert "recovery_stage" not in record


@pytest.mark.parametrize("execution_error", [False, True])
def test_recovery_after_rollback_stops_the_remaining_actions_and_rounds_without_credit(lab, execution_error):
    lab.args.verify_each = True
    samples = [20, 0] if execution_error else [20, 20, 20, 0]
    status, record = lab.run(*samples, execution_error=execution_error, model_calls=1)
    assert status == 0
    assert record["outcome"] == "resolved_without_verified_fix"
    assert record["recovery_stage"] == "after_rollback"
    assert lab.events.count("frontend") == lab.events.count("undo") == 1
    assert "cartservice" not in lab.events
    [rnd] = record["rounds"]
    assert rnd["effective_observation"] == rnd["after_rollback"]
    assert rnd["after_rollback"]["resolved"] and rnd["kept"] is False
    assert record["total_tokens"] == 19


def test_verified_recovery_in_the_last_allowed_round_still_counts(lab):
    lab.args.rounds = 2
    lab.args.verify_each = True
    # The first trial is partially helpful. The second fails to improve it
    # and rolls back. Only the next round verifies a full recovery.
    status, record = lab.run(20, 8, 8, 8, 7, 0, model_calls=2)
    assert status == 0 and record["outcome"] == "resolved"
    assert record["total_tokens"] == 38
    first, second = record["rounds"]
    assert second["before"] == first["effective_observation"]
    # Retrying the already-kept frontend change is a no-op. Only the
    # cartservice trial gets credit, so the whole batch is never marked kept.
    unchanged, verified = second["trials"]
    assert unchanged["decision"] == "unchanged" and second["kept"] is None
    assert verified["kept"] and second["effective_observation"]["resolved"]


def test_unresolved_last_window_still_exhausts_the_round_budget(lab):
    lab.args.rounds = 1
    status, record = lab.run(20, 8, model_calls=1)
    assert status == 0 and record["outcome"] == "rounds_exhausted"
    assert record["rounds"][0]["kept"]


@pytest.mark.parametrize(
    "reply,outcome,status",
    [
        ("empty", "agent_stopped", 0),
        ("broken", "no_plan", 0),
        ("error", "agent_error", 1),
    ],
)
def test_early_model_exit_preserves_its_own_status(lab, reply, outcome, status):
    code, record = lab.run(20, reply=reply, model_calls=1)
    assert code == status and record["outcome"] == outcome
    assert "frontend" not in lab.events and "cartservice" not in lab.events
    assert record["total_tokens"] == 19


@pytest.mark.parametrize(
    "window",
    [
        {},
        {"requests": 20},
        {"requests": -2, "resolved": False},
        {"requests": True, "resolved": True},
        {"requests": 30, "resolved": 0},
    ],
)
def test_malformed_initial_observation_never_triggers_a_model_call(lab, window):
    status, record = lab.run(window)
    assert status == 3 and record["outcome"] == "verification_error"
    assert not record["rounds"] and record["total_tokens"] == 0
