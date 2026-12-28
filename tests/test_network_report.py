import json

import pytest

from scripts import network_report_eval as ev
from scripts import network_report_trial as trial

REPORT = "原话说明被测端和观察时间，另一句用来比较。"
QUOTE = REPORT[:11]


def vote(**kwargs):
    item = {
        "subject": "cartservice",
        "stance": "支持",
        "first": True,
        "second": True,
        "third": True,
        "q1": QUOTE,
        "q2": "",
        "q3": "",
    }
    return {"probe": {**item, **kwargs}}


def paired(left, right):
    return ev.pair(REPORT, [left, right], "probe")[:2]


@pytest.mark.parametrize("key", ["first", "second", "third"])
def test_need_all_three_and_location(key):
    weak = vote(**{key: False})
    assert paired(weak, weak) == ("lead", "cartservice")
    assert paired(vote(), weak) == ("split", "")
    assert paired(vote(), vote()) == ("bound", "cartservice")
    assert paired(vote(stance="未绑定"), vote(stance="未绑定")) == (
        "lead",
        "cartservice",
    )


def test_different_quotes_ok_but_not_contradictory_conclusions():
    assert paired(vote(), vote(q1=REPORT[5:])) == ("bound", "cartservice")
    assert paired(vote(), vote(subject="frontend")) == ("split", "")
    assert paired(vote(), vote(stance="反证")) == ("split", "")
    assert paired(vote(first=False), vote(third=False)) == ("lead", "cartservice")


@pytest.mark.parametrize(
    "bad",
    [
        vote(q1=""),
        vote(q1="短"),
        vote(q1=QUOTE + "X"),
        vote(q2=QUOTE + "X"),
        vote(subject=""),
        None,
    ],
)
def test_incomplete_citations_are_not_absence(bad):
    assert paired(vote(), bad) == ("invalid", "")


def test_explicit_absence():
    none = vote(
        stance="没有", subject="", first=False, second=False, third=False, q1=""
    )
    assert paired(none, none) == ("none", "")
    assert paired(none, vote()) == ("split", "")
    assert paired(none, vote(stance="没有")) == ("invalid", "")
    assert (
        ev.extract(REPORT, {"endpoint": "", "endpoint_quote": ""}, "endpoint")[0]
        == "none"
    )
    assert (
        ev.extract(
            REPORT, {"endpoint": "frontend", "endpoint_quote": QUOTE}, "endpoint"
        )[0]
        == "claimed"
    )


def test_service_and_scope():
    rows = [
        {"op": op}
        for op in (
            "logs cartservice",
            "logs cartservice-n7q container",
            "logs cartservice2-t",
            "logs sidecar cartservice",
            "events",
            "events other",
            "invalid",
        )
    ]
    assert ev.select(rows, "cartservice") == rows[:2]
    assert ev.select(rows) == [rows[4]]
    with pytest.raises(ValueError):
        ev.select(rows, "")
    assert ev.coverage(None, "x")["x_sent"] is None
    assert ev.coverage([], "x")["x_sent"] == 0


def test_receipts(tmp_path):
    entry = {"n": 1, "op": "events", "lines": 0, "bytes": 0, "digest": "a" * 64}
    missing = {"n": 2, "op": "events"}
    for item in (entry, missing):
        (tmp_path / f"{item['n']:02d}.json").write_text(json.dumps(item))
    grade = {"queries": 2, "errors": 1}
    assert ev.coverage(ev.calls(tmp_path, grade), "x") == {
        "x_sent": 2,
        "x_receipts": 1,
        "x_fail": 1,
        "x_empty": 1,
    }
    assert ev.intersection([entry, entry, missing], [entry, missing]) == 1
    assert ev.intersection([entry], [dict(entry, op="events y")]) == 0
    assert ev.intersection([entry], [dict(entry, digest="b" * 64)]) == 0
    for broken in (dict(grade, queries=3), dict(grade, errors=0)):
        with pytest.raises(ValueError):
            ev.calls(tmp_path, broken)
    for broken in (dict(missing, digest="x"), dict(missing, n=10)):
        (tmp_path / "02.json").write_text(json.dumps(broken))
        with pytest.raises(ValueError):
            ev.calls(tmp_path, grade)


def test_association_does_not_promote_a_counterexample():
    assert ev.association("lead", "cartservice", "", "cartservice") == ""
    yes = "bound/cartservice/支持-111|bound/cartservice/支持-111"
    no = yes.replace("支持", "反证")
    assert ev.association("bound", "cartservice", yes, "cartservice") == "same_support"
    assert ev.association("bound", "cartservice", no, "cartservice") == "same_counter"
    assert ev.association("bound", "cartservice", yes, "frontend") == "other_support"
    assert (
        ev.association("bound", "cartservice", no, "")
        == "no_consensus_endpoint_counter"
    )


def test_anonymous_prompt_excludes_non_report_fields():
    prompt = trial.packet(
        {
            "report": REPORT,
            "ticket": "task",
            "author": "HIDDEN",
            "tool": "HIDDEN",
            "answer": "HIDDEN",
        }
    )
    assert REPORT in prompt and "HIDDEN" not in prompt
    assert len(trial.CASES) == 6 and all(c.startswith("FL") for c in trial.CASES)


def test_two_reports_must_not_share_votes():
    with pytest.raises(ValueError):
        ev.blinded(
            {("FL02", "sol"): {"report": REPORT}},
            [{"case": "FL02", "author": "sol", "rep": 1, "decision": None}] * 2,
        )
