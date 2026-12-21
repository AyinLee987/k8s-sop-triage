"""Check separation between the archived report, the two cards and the blind labels."""

import json
from pathlib import Path

import pytest

from scripts import catalog_handoff_trial as pilot


@pytest.fixture
def replay():
    path = Path(__file__).parent / "fixtures/catalog_handoff_trial.json"
    return pilot.load(), json.loads(path.read_bytes())


def test_reviewer_sees_identical_history_and_reference(replay):
    data, _ = replay
    cards = {pilot.arm(i): pilot.card(data, i) for i in pilot.TICKETS}
    assert data[1] == "unexplained.0，发出 #3 / 回包 #4，发出 #12 / 回包 #13"
    assert cards["located"].replace(data[1], "未提供") == cards["plain"]
    assert len(set(pilot.manifest(data).values())) == 2
    for card in cards.values():
        assert card.count(pilot.REFERENCE) == 1 and card.endswith(pilot.OUTPUT)
        assert all(s not in card for s in ("FL04", "passed", "claim_turn", "visible_from", "tool_call_id"))
        assert all(s in card for s in ("not_causes.0.why", "root_causes.0.cause", "unexplained.0"))


def test_recount_by_blind_position_not_ticket_number(replay):
    material, log = replay
    snapshot = pilot.summarize(material, log)
    assert snapshot["plain"] == {
        "n": 3,
        "access_context": 0,
        "separates": 3,
        "field": 3,
        "caller": 3,
        "unresolved": 3,
        "harm": 0,
    }
    assert snapshot["located"] == {**snapshot["plain"], "access_context": 3}
    assert not snapshot["answer_digests_checked"]
    log["blind_verdict"]["separates"].remove(1)
    log["blind_verdict"]["harm"].append(3)
    changed = pilot.summarize(material, log)
    assert changed["located"] == {**snapshot["located"], "separates": 2}
    assert changed["plain"] == {**snapshot["plain"], "harm": 1}


@pytest.mark.parametrize("mistake", ["model", "pointer", "answer", "order", "rerate", "missing"])
def test_reject_changed_packet_or_broken_assignment(replay, mistake):
    data, log = replay
    answers = None
    if mistake == "model":
        log["model"] += "-other"
    elif mistake == "pointer":
        data = data[0], data[1] + " hint"
    elif mistake == "answer":
        answers = {ticket: {} for ticket in log["responses"]}
    elif mistake == "order":
        log["blind_order"].reverse()
    elif mistake == "rerate":
        log["blind_verdict"]["separates"].append(1)
    elif mistake == "missing":
        log["responses"].popitem()
    with pytest.raises(ValueError):
        pilot.summarize(data, log, answers=answers)
