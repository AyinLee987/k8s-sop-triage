"""The report question must survive opt-in review without becoming an alert or change."""

from argparse import Namespace
from copy import deepcopy

import pytest
from test_decision_preview_observer import _model, _walk
from test_restart_claim import case

from scripts import decision_previews as cli
from triage import decision_previews, restart_claim


@pytest.mark.parametrize("scope", decision_previews.SCOPES)
@pytest.mark.parametrize("other", [True, False])
def test_question_is_additive_and_cleared_for_the_next_choice(scope, other):
    rows = case(other=other)["messages"]
    before = deepcopy(rows)
    off = decision_previews.inspect(rows, scope=scope)
    on = decision_previews.inspect(rows, scope=scope, evidence=True)
    note = on.pop("restart_check")
    assert note["state"] == "scope_only" and note["turn"] == 3
    assert on == off and off["answer"] is None and off["tool"] is None
    assert "restart_check" not in decision_previews.inspect(rows[:-2], scope=scope, evidence=True)
    for evidence in (True, False):
        watcher, alerts = _walk(rows, scope, evidence=evidence)
        assert not alerts and watcher.restart_check == (note if evidence else None)
        watcher.inspect_choices(_model(rows[-1]))
        assert watcher.restart_check is None
    assert rows == before


def test_cli_even_when_nothing_is_selected(monkeypatch):
    rows = case()["messages"]
    monkeypatch.setattr(
        cli.dispatch_review,
        "_inputs",
        lambda _: [(None, rows), ("FL00-r0", case(text="已知第一项")["messages"])],
    )
    off = cli.collect(Namespace(scope="answer", evidence=False))
    on = cli.collect(Namespace(scope="answer", evidence=True))
    text = cli.render(on)
    (note,) = on.pop("restart_checks")
    assert "private" not in text + repr(on) + repr(note)
    assert note["run"] is None and text.count(restart_claim.describe(note)) == 1
    assert on == off and not on["selected"] and not on["reviews"]
    assert "重启计数覆盖" not in cli.render(off)
