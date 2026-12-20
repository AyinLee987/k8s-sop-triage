"""Paired counterfactuals must differ in the requested time evidence, not in the handoff text."""

import pytest

from scripts import log_display_decisions as study


def test_balanced_pairs_and_only_safe_read_fields():
    deck = study.assignment()
    assert len(set(deck.values())) == len(deck) == 8
    for i in deck:
        decision = study.observed(i)
        if decision["action"] == "read":
            decision.pop("action")
            assert study.lab.query(decision)
        else:
            assert decision["count"] == len(decision["ids"])


def test_frozen_initial_queries_cover_distinct_tool_clock_outcomes():
    for wide in (False, True):
        p = study.first(wide)
        window = study.lab.decision_windows.compare(study.lab.query(p))
        assert study.lab._ms(p["start_time"]) <= -150 and study.lab._ms(p["end_time"]) >= 300
        assert (window.effective[1] >= window.requested[1]) == wide


def test_a_report_is_not_credited_when_only_one_counterfactual_matches(monkeypatch):
    lab = study.lab
    monkeypatch.setattr(lab, "fixture", lambda src, args, kind, inside: inside)

    def page(inside, params, number):
        narrow = study.first(False) == params
        return ("narrow" if narrow else str(inside)), (inside, narrow)

    monkeypatch.setattr(lab, "read", page)
    monkeypatch.setattr(
        lab, "target", lambda rows, kind: ["b27", "h51"] if rows == (True, False) else ["b27"]
    )

    def card(api, wide, hint):
        body = page(api, study.first(wide), 1)[0]
        return body + ("\n\n" + study.drift_prompt._COUNT_GUIDE + study._GUIDE if hint else "")

    monkeypatch.setattr(study, "packet", card)
    stats = study.replay(None)
    assert stats["plain"]["already_distinct"] == 2 and stats["plain"]["second_loses_distinction"] == 1
    assert stats["guide"]["direct_supported"] == stats["guide"]["resolved"] == 2
    monkeypatch.delitem(study._READS, 9026)
    monkeypatch.setitem(study._REPORTS, 9026, ["b27"])
    assert study.replay(None)["guide"]["wrong_or_unsupported"] == 1
    monkeypatch.setattr(study, "packet", lambda *args: "identical")
    with pytest.raises(ValueError):
        study.replay(None)
