import pytest

from scripts import history_transfer as review


def test_mixes_original_batches_without_resampling_missing_ones():
    table = review.design()
    assert table == review.design() and len(table) == 74
    for n in (1, 2):
        keys = [k for k, arm, r in table.values() if r == n and arm == "open"]
        assert len(keys) == 37 and set(keys) == set(review.roster()) - review.EXCLUDED


def test_uses_only_visible_clock_and_prompt(monkeypatch):
    item = {"prompt": "Ticket", "result": "Prose"}
    stamp = "The current UTC date and time are 2026-01-02 10:34:56.123456+00:00. The current UTC timestamp in seconds is 1767350096."
    msg = {
        "role": "user",
        "content": "Ticket Host instructions. " + stamp + " Unrelated suffix",
    }
    monkeypatch.setattr(review.io, "history", lambda _: [msg])
    monkeypatch.setattr(review.archive_check, "inspect", lambda _: {"prose": True})
    monkeypatch.setattr(
        review.io, "diagnosis_block", lambda _: ({"root_causes": []}, "complete")
    )
    monkeypatch.setattr(review.task.first.screen, "strip_decision", lambda x: x)
    assert review.extract(item) == {
        "ticket": "Ticket\n" + stamp,
        "body": "Prose",
        "list": [],
    }
    msg["content"] += stamp
    with pytest.raises(ValueError):
        review.extract(item)


def test_cannot_route_to_a_targeted_instruction():
    with pytest.raises(ValueError):
        review.prompt({}, "specific")
