"""Shared context, strict single-action forks and honest proposal receipts."""

import json
from copy import deepcopy

import pytest

from scripts import monitor_branch as t


def case():
    return t.first_gap.cohort()[1]["FL03-r2"]


def test_no_sector_or_hidden_data_in_autonomous_input():
    jobs, packets, lock = t.prepare()
    assert lock == t.PROPOSAL_LOCK and len(packets) == 6
    for slot, (name, arm) in jobs.items():
        trial = packets[slot]
        text = trial["input"]["prompt"]
        assert arm == "P" and name not in text and t.HINT not in text
        assert trial["replies"][0] == "proposal"
        assert trial["replies"][-1] in text
        assert (
            trial["input"]["model"] == "gpt-6.2-sol"
            and trial["input"]["effort"] == "high"
        )
        assert trial["schema"] == t.trial.SHAPE


def test_forks_have_identical_draft_and_observation_except_for_counts():
    c = case()
    n = len(c["pages"])
    for first in range(1, n + 1):
        for draft in range(1, n + 2):
            if first == draft:
                with pytest.raises(ValueError):
                    t.packet(c, choice=(first, draft), arm="A")
                continue
            control, feedback = (
                t.packet(c, choice=(first, draft), arm=arm) for arm in "AB"
            )
            msg = feedback["input"]["prompt"]
            line = next(v for v in msg.splitlines() if v.startswith(t.HINT))
            assert json.loads(line[len(t.HINT) :]) == [
                [i, t.a.effects(c, (first, i))[0] - t.a.effects(c, (first,))[0]]
                for i in range(1, n + 1)
                if i != first
            ]
            feedback["input"]["prompt"] = msg.replace(line + "\n", "")
            assert feedback == control
            assert f"第二步草案编号 {draft}" in msg
            assert t.state(c, (first,)) in msg
            assert control["replies"] == [
                "review",
                *[t.state(c, (first, i)) for i in range(1, n + 1)],
                t.state(c, (first,)),
            ]


def test_review_does_not_disclose_whether_an_untried_pair_is_exact():
    c = case()
    modified = deepcopy(c)
    modified["states"][6][2] = 0
    for arm in "AB":
        before, after = (t.packet(d, choice=(2, 3), arm=arm) for d in (c, modified))
        assert before["input"] == after["input"]
        assert before["replies"][3] != after["replies"][3]


def test_first_stop_requires_stopped_draft():
    c = case()
    with pytest.raises(ValueError):
        t.packet(c, choice=(6, 3), arm="B")
    p = t.packet(c, choice=(6, 6), arm="B")
    assert p["replies"][-1] == t.state(c, ())
    assert t.HINT + "[]" in p["input"]["prompt"]


def test_proposal_requires_first_receipt_before_second_batch(tmp_path, monkeypatch):
    calls = [{"end": 8, "ok": True}, {"batch": 8, "ok": True}]
    monkeypatch.setattr(
        t.trial, "execute", lambda *args, **kwargs: {"calls": calls, "issue": ""}
    )
    assert t.session(tmp_path, t.packet(case()), audit=True)["issue"] == "sequence"
    calls[1]["batch"] = 9
    assert not t.session(tmp_path, t.packet(case()), audit=True)["issue"]
    assert (
        t.session(tmp_path, t.packet(case(), choice=(2, 3), arm="A"), audit=True)[
            "issue"
        ]
        == "sequence"
    )
