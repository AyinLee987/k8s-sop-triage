"""A solver sees only the protocol and the receipts of its own decisions."""

from __future__ import annotations

import json
from copy import deepcopy

import pytest
from test_business_challenge import source
from test_business_timeline import solve

from experiments.business import timeline
from experiments.business.timeline_session import Exchange, _read


@pytest.fixture
def exchange(tmp_path):
    root = tmp_path / "batch"
    timeline.build(source(tmp_path / "seed"), root, seed=20261219)
    names = sorted(p.name for p in (root / "tasks").iterdir())
    return Exchange(root, tmp_path / "owner", names)


def test_each_prefix_runs_the_original_protocol_without_feedback(exchange, tmp_path):
    private = exchange.batch / "private" / "answers.json"
    withheld = tmp_path / "unused.json"
    private.rename(withheld)
    packet = exchange.start()
    solvers = {
        k: solve({**packet["protocol"], "session": card["session"], "as_of": card["as_of"]})
        for k, card in packet["tickets"].items()
    }
    actions = {k: next(agent) for k, agent in solvers.items()}
    for n in range(1, 6):
        old = deepcopy(packet)
        packet = exchange.accept(n, actions)
        for k, card in packet["tickets"].items():
            assert card["history"][:-1] == old["tickets"][k]["history"]
            assert card["submitted"] == (n == 5)
            assert card["remaining"] == max(4 - n, 0)
            assert card["history"][-1]["request"] == actions[k]
            if n == 5:
                assert card["history"][-1]["reply"] == {"received": True}
        if n < 5:
            actions = {
                k: agent.send(packet["tickets"][k]["history"][-1]["reply"]) for k, agent in solvers.items()
            }
    out = tmp_path / "logs"
    assert exchange.finish(5, out) == packet
    with pytest.raises(FileExistsError):
        exchange.finish(5, out)
    withheld.rename(private)
    assert timeline.score(exchange.batch, out)["joint"] == 15


def test_early_submission_and_invalid_queries_do_not_cross_tickets(exchange, tmp_path):
    ex = Exchange(exchange.batch, tmp_path / "pair", list(exchange.names.values())[:2])
    packet = ex.start()
    assert all(not t["history"] for t in packet["tickets"].values())
    with pytest.raises(ValueError):
        ex.accept(1, {"A": {"op": "submit"}})
    actions = {"A": {"op": "submit"}, "B": {"op": "bad_request"}}
    after = ex.accept(1, actions)
    assert after["tickets"]["A"]["submitted"]
    assert after["tickets"]["B"]["remaining"] == 3
    assert after["tickets"]["B"]["history"][0]["reply"] == {"error": "invalid_query"}
    with pytest.raises(FileExistsError):
        ex.accept(1, actions)
    with pytest.raises(ValueError):
        ex.accept(2, actions)
    with pytest.raises(ValueError):
        ex.finish(1, tmp_path / "too_early")
    final = ex.accept(2, {"B": {"op": "submit"}})
    assert final["tickets"]["A"] == after["tickets"]["A"]
    assert final == ex.finish(2, tmp_path / "done")


def test_prior_packet_or_action_edit_blocks_new_receipt(exchange, tmp_path):
    packet = exchange.start()
    first = {k: {"op": "ledger", "value": t["session"]} for k, t in packet["tickets"].items()}
    exchange.accept(1, first)
    f = exchange.root / "actions-1.json"
    before = f.read_bytes()
    first["A"]["op"] = "activity"
    f.write_text(json.dumps(first), encoding="utf-8")
    with pytest.raises(ValueError):
        exchange.accept(2, first)
    assert not (exchange.root / "actions-2.json").exists()
    f.write_bytes(before)
    (exchange.root / "input-2.json").write_text("{}", encoding="utf-8")
    with pytest.raises(ValueError):
        exchange.accept(2, first)


def test_duplicate_keys_do_not_silently_replace_a_decision(tmp_path):
    f = tmp_path / "choice.json"
    f.write_text('{"A":{"op":"trace","op":"ledger"}}', encoding="utf-8")
    with pytest.raises(ValueError):
        _read(f)
