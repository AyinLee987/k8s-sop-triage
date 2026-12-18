"""Status-field hints are scoped to the receipt boundary, never a finding against the decision."""

from argparse import Namespace
from copy import deepcopy

import pytest
from test_cart_stream import _ARGS
from test_decision_drift_observer import _choose, _inspect, _model, _tools
from test_decision_filters import _messages
from test_decision_status import _ID, _TIME, sample
from test_drift_stream_replay import _OFFLINE, _steps

from scripts import decision_drift as cli
from scripts import drift_stream_replay as replay
from triage import decision_drift
from triage.decision_drift_observer import DriftObserver


def test_boundary_and_no_verdict_even_if_display_contains_nothing_else(monkeypatch):
    messages = _messages(sample(), sample("broken"), sample(), batch=3)
    original = deepcopy(messages)
    monkeypatch.setattr(cli.dispatch_review, "_inputs", lambda args: [("example", messages)])
    info = cli.collect(Namespace(verify=True, stdin=False))
    assert original == messages
    record = info["records"][0]
    assert [row["issued"] for row in record["status_pages"]] == [1, 3]
    assert record["events"] == record["errors"] == record["first_issue"] == record["gaps"] == []
    assert info["issues"]["with_issue"] == 0
    assert "status_pages" not in decision_drift.pending(messages[:1], compacted=False)
    assert decision_drift.pending(messages, compacted=False)["status_pages"] == record["status_pages"]
    assert decision_drift.pending(messages, compacted=True) is None
    info["archive_comparison"] = {}
    record["archive_by_issued"] = [3, 2, 1]
    text = cli.render(info)
    assert "第 2 轮看到第 1 轮 #1（归档 #3）" in text
    assert "若要查 HTTP 500" in text and "另有 1 行未展示" in text
    assert all(s not in text for s in (_ID, _TIME, "ERROR", "frontend", "private"))
    note = cli._status_note({**record["status_pages"][0], "available": 1})
    assert "未展示" not in note and "仅说明" in note


def test_drift_observer_only_shows_newly_arrived_page():
    past = [{"role": "user", "content": "question"}]
    rows = [*past, *_messages(sample(), sample("broken"))]
    actor = DriftObserver(past, **_ARGS)
    for i in (1, 3, 5):
        model = _model(rows[i])
        _inspect(actor, model)
        assert actor.current is None
        _choose(actor, rows[:i], model, tools=_tools())
        assert actor.current and not actor.first_issue and not actor.first
        assert ("status_pages" in actor.current) == (i == 3)
        if i == 3:
            actor.current["status_pages"][0]["visible_from"] = 99


@pytest.mark.parametrize("damage", ["omitted", "issued", "arrival", "count", "source", "extra"])
def test_prefix_rejects_mistimed_or_inaccurate_proof(damage):
    history = _messages(sample())
    report = decision_drift.locate(history, compacted=False)
    (p,) = report["status_pages"]
    if damage == "omitted":
        del report["status_pages"]
    elif damage == "issued":
        p["issued"] = True
    elif damage == "arrival":
        p["visible_from"] = 1
    elif damage == "count":
        p["available"] = 3
    elif damage == "source":
        p["fields"]["timestamp"] = 1.0
    else:
        p["raw_text"] = "never include"
    with pytest.raises(ValueError):
        cli._check_steps(history, report)


@pytest.mark.parametrize("damage", ["missing", "early", "stale", "ghost", "count"])
def test_stream_compares_exact_pages_per_boundary(damage):
    steps = _steps()
    proof = decision_drift.locate(_messages(sample()), compacted=False)["status_pages"]
    record = {**_OFFLINE, "status_pages": proof}
    steps[1][0]["status_pages"] = deepcopy(proof)
    assert replay.check(steps, record)["status_pages"] == 1
    if damage == "missing":
        steps[1][0].pop("status_pages")
    elif damage in ("early", "stale"):
        steps[0 if damage == "early" else 2][0]["status_pages"] = proof
    elif damage == "ghost":
        proof.append({**proof[0], "visible_from": 4})
    else:
        steps[1][0]["status_pages"][0]["shown"] = True
    with pytest.raises(ValueError):
        replay.check(steps, record)
