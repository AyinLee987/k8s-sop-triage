"""Run the change matrix with an in-memory transport and independent synthetic responses."""

import json
from types import SimpleNamespace

import pytest
from test_endpoint_overlap_review import _exchange
from test_service_targets_controls import _synthetic

from scripts import service_window_dispatch as study


class Memory:
    def __init__(self, reverse):
        self.messages = []
        self.reverse = reverse
        self.costs = []

    def send(self, api, original, expected, history, backend):
        assert original == expected
        self.messages.append(expected)
        for q in expected["tool_calls"][:: -1 if self.reverse else 1]:
            args = json.loads(q["function"]["arguments"])
            assert all(r["result"]["params"] != args for r in history)
            body = backend(q["id"], study.controls.queries._compact(args))
            _, reply, record = _exchange(args, json.loads(body), q["id"])
            self.messages.append(reply)
            self.costs.append((len(q["function"]["arguments"].encode()), len(reply["content"].encode())))
            history.append(record)


@pytest.fixture
def memory(monkeypatch):
    def fake(folder, template, params, url, pages):
        name = (params["field_selector"] or params["label_selector"]).split("=")[1]
        assert url == study.controls._path(name, params["kind"])
        return _synthetic(name, params["kind"], pages)[2]["result"]["data"]

    monkeypatch.setattr(study.controls.paged, "reply", fake)
    return SimpleNamespace(counts=SimpleNamespace(errors=0, backend_calls=0))


def test_absolute_counts_and_measured_costs_with_stable_controls(memory):
    pools = []

    def make(reverse):
        pool = Memory(reverse)
        pools.append(pool)
        return pool

    report = study.experiment(memory, None, None, make)
    summary = report["summary"]
    assert summary["services"] == 12 and summary["cases"] == len(pools) == 120
    assert summary["model_calls"] == 0 and summary["reversed_first_batches"] == 60
    assert summary["dispatches"] == sum(len(pool.costs) for pool in pools) == 480
    assert all(
        [m["role"] for m in p.messages]
        == ["assistant", "tool", "tool", "assistant", "tool", "assistant", "tool"]
        for p in pools
    )
    baseline, limited, checked = (summary["arms"][k] for k in study._ARMS)
    assert baseline == {
        "cases": 120,
        "correct": 24,
        "missed": 12,
        "unsupported": 12,
        "wrong": 72,
        "additional_calls": 0,
        "arguments_bytes": 0,
        "reply_bytes": 0,
    }
    assert limited == {
        "cases": 120,
        "missed": 108,
        "required_review": 12,
        "additional_calls": 0,
        "arguments_bytes": 0,
        "reply_bytes": 0,
    }
    assert checked == {
        "cases": 120,
        "additional_calls": 120,
        "correct": 108,
        "required_review": 12,
        "arguments_bytes": sum(p.costs[-1][0] for p in pools),
        "reply_bytes": sum(p.costs[-1][1] for p in pools),
    }
    stable = report["profiles"]["stable"]
    assert stable["all_history"]["correct"] == stable["boundary_and_read"]["correct"] == 24
    assert report["profiles"]["onset"]["all_history"]["unsupported"] == 12
    assert report["profiles"]["recovery"]["all_history"]["missed"] == 12
    for secret in ("jq_expr", "192.0.2.", "kubernetes_jq_query", "tool_call_id", "boutique", "frontend"):
        assert secret not in json.dumps(report)


@pytest.mark.parametrize("name,hidden,old,new,reverse", list(study._matrix()))
def test_untouched_side_identical_and_only_hidden_state_is_manipulated(name, hidden, old, new, reverse, memory):
    before = study._snapshot(name, old)
    after = study._snapshot(name, new)
    assert [kind for kind in before if before[kind] != after[kind]] == (
        [] if old == new else [study.trial._KINDS[hidden]]
    )
    pool = Memory(reverse)
    session = study._Session(memory, None, None, pool, name)
    rows = study._case(session, hidden, old, new)
    assert rows["boundary_and_read"]["required_review" if new == "unknown_ready" else "correct"] == 1
    assert [r["result"]["params"]["kind"] for r in session.history[-2:]] == (
        ["services", "endpointslices"] if hidden == "slice" else ["endpointslices", "services"]
    )
    assert all(
        r["result"]["params"] == study.controls._fixed(name, r["result"]["params"]["kind"])
        for r in session.history[-2:]
    )


@pytest.mark.parametrize("damage", ("backend", "args", "lost", "prefix", "receipt", "wrong_turn", "stale"))
def test_no_optimistic_count_from_incoherent_dispatch(memory, monkeypatch, damage):
    original = Memory.send

    def damaged_send(self, api, batch, expected, history, backend):
        if len(history) == 3:
            if damage == "args":
                batch["tool_calls"][0]["function"]["arguments"] = "{}"
                expected["tool_calls"][0]["function"]["arguments"] = "{}"
            if damage == "backend":
                backend("not-issued", {})
            original(self, api, batch, expected, history, backend)
            if damage == "lost":
                self.messages.pop()
            if damage == "prefix":
                self.messages[1]["content"] += " "
            if damage == "receipt":
                history[-1]["result"]["data"] = "{}"
        else:
            original(self, api, batch, expected, history, backend)

    monkeypatch.setattr(Memory, "send", damaged_send)
    run = study.service_assist.run

    def tamper(*args, **kwargs):
        result = run(*args, **kwargs)
        if result.state == "checked":
            if damage == "wrong_turn":
                result.summary["evidence"]["service"][0]["turn"] = 2
            if damage == "stale":
                result.summary["selector"] = "matches"
        return result

    monkeypatch.setattr(study.service_assist, "run", tamper)
    with pytest.raises(ValueError):
        study._case(
            study._Session(memory, None, None, Memory(False), "frontend"), "service", "aligned", "selector"
        )


def test_fresh_file_and_sanitized_errors(tmp_path, monkeypatch, capsys):
    called = []

    def fail(*args):
        called.append(1)
        raise RuntimeError("private")

    monkeypatch.setattr(study, "reproduce", fail)
    path = tmp_path / "result.json"
    argv = ["--source", "unused", "--jq", "unused", "--out", str(path)]
    with pytest.raises(SystemExit):
        study.main(argv)
    assert "private" not in capsys.readouterr().err and not path.exists()
    path.write_bytes(b"safe")
    with pytest.raises(SystemExit):
        study.main(argv)
    assert called == [1] and path.read_bytes() == b"safe"
