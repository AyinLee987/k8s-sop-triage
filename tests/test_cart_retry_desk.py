"""The investigator sees one actual response at a time."""

import json
from itertools import product

import pytest
from test_cart_retry_probe import sample

from experiments.business import cart_retry_desk as desk


@pytest.fixture
def runs(monkeypatch):
    calls = []

    def capture(source, trial):
        calls.append(trial)
        return sample(trial)

    monkeypatch.setattr(desk.lab, "capture", capture)
    return calls


def test_only_error_cases_have_tickets():
    deck = desk.assignment()
    assert len(set(deck.values())) == len(deck) == 7
    assert set(deck.values()) == {c for c in desk.ALL if sample(c)["Observed"]["HTTP"] == 500}
    assert len({json.dumps(desk.display("open", sample(c))) for c in deck.values()}) == 1


@pytest.mark.parametrize("ticket", list(desk.assignment()))
def test_same_original_reads_with_new_trials(tmp_path, ticket, runs):
    original = desk.assignment()[ticket]
    for i, action in enumerate(("open", "headers", "both", "dial", "attempts")):
        receipt = desk.ask(None, tmp_path, ticket, action)
        assert receipt["step"] == i and receipt["action"] == action
        if action == "both":
            assert set(receipt) == {"trial_HTTP", "trial_codes", "action", "step"}
            assert receipt["trial_HTTP"] == (200 if original.once else 500)
        else:
            assert not any(key in receipt for key in ("Case", "Observed", "Signals", "once", "Registry"))
            assert receipt == {"step": i, "action": action, **desk.display(action, sample(original))}
        saved = (tmp_path / str(ticket) / f"{i}.json").read_text()
        assert json.loads(saved) == receipt
    assert runs == [original, desk.lab.Conditions(original.once, False, False)]
    with pytest.raises(ValueError):
        desk.ask(None, tmp_path, ticket, "client")
    with pytest.raises(FileExistsError):
        desk.ask(None, tmp_path, ticket, "open")
    assert len(runs) == 2


@pytest.mark.parametrize("trial,action", list(product(desk.ALL, desk.TRIALS)))
def test_trial_changes_only_one_request(trial, action):
    after = desk.change(trial, action)
    assert after.once == trial.once
    assert after.disable == (False if action in ("client", "both") else trial.disable)
    assert after.early == (False if action in ("header", "both") else trial.early)


def test_no_original_no_evidence(tmp_path, runs):
    ticket = next(iter(desk.assignment()))
    for action in ("dial", "header", "other", "../open"):
        with pytest.raises(ValueError):
            desk.ask(None, tmp_path, ticket, action)
    assert not runs
    desk.ask(None, tmp_path, ticket, "open")
    (tmp_path / str(ticket) / "original.json").write_text("{}")
    with pytest.raises(ValueError):
        desk.ask(None, tmp_path, ticket, "dial")
