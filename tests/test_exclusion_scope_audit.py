"""Synthetic cases where denial scope and a name on a list disagree."""

from copy import deepcopy

import pytest

from scripts import exclusion_scope_audit as a


def hit(kind="network", span=20, counter=None):
    anchor = [span, span + 7, "a" * 64] if type(span) is int else span
    return ["cartservice", kind, anchor, counter]


def doc():
    return {
        "status": "complete",
        "roots": ["redis-cart"],
        "rows": [
            {
                "index": 1,
                "span": [45, 90],
                "A": ["cartservice", "redis-cart"],
                "B": ["cartservice"],
                "C": ["cartservice"],
                "signals": [],
            }
        ],
    }


@pytest.mark.parametrize(
    ("x", "y", "state"),
    [
        ([], [], "none"),
        ([hit()], None, "missing"),
        ([hit("limited")], [hit("app")], "none"),
        ([hit("minor")], [hit()], "single"),
        ([hit("whole")], [hit("network")], "scope_split"),
        ([hit(span="absent")], [hit()], "unbound"),
        ([hit(counter="multiple")], [hit()], "unbound"),
        ([hit(counter=[4, 23, "b" * 64])], [hit()], "counter"),
        ([hit("whole")], [hit("whole")], "paired"),
        ([hit()], [hit()], "paired"),
    ],
)
def test_vote_join(x, y, state):
    result = a.detail({"list": doc()}, "cartservice", "network", [x, y])
    assert result["state"] == state


def test_name_overlap_does_not_prove_that_the_sentence_was_localized():
    row = {"list": doc()}
    one = a.detail(row, "cartservice", "network", [[hit("limited"), hit()], [hit()]])
    assert one["state"] == "paired" and one["shared"]
    assert one["votes"] == [[2], [1]]
    assert one["screen"]["B"] == {"rows": [1], "overlap": []}
    two = a.detail(row, "cartservice", "network", [[hit(span=46)], [hit(span=53)]])
    assert not two["shared"] and two["screen"]["C"]["overlap"] == [1]
    three = a.detail(row, "redis-cart", "network", [[hit()], [hit()]])
    assert three["state"] == "none" and three["screen"]["A"]["rows"] == [1]
    assert not three["screen"]["B"]["rows"]


def test_malformed_quote_accounting_keeps_related_claims():
    m = {"marks": [hit(), hit(span="absent"), hit(counter="multiple")], "issue": ""}
    assert a.inspect_votes(m, 30) == {
        "items": 3,
        "located": 2,
        "absent": 1,
        "counter": 1,
        "bad_counter": 1,
    }
    with pytest.raises(ValueError):
        a.inspect_votes(m, 21)
    with pytest.raises(ValueError):
        a.inspect_votes({**m, "issue": "exit"}, 30)


@pytest.mark.parametrize(
    "change",
    [
        {"index": 2},
        {"B": []},
        {"A": ["other"]},
        {"C": []},
        {"span": [3, 101]},
        {"signals": ["other"]},
    ],
)
def test_screen_invariants(change):
    d = doc()
    a.validate_screen(d, 100)
    d["rows"][0].update(change)
    with pytest.raises(ValueError):
        a.validate_screen(d, 100)


def test_one_ticket_two_causes_never_counted_as_two_tickets(monkeypatch):
    labels = {
        "s": {
            "case": "FL02",
            "source": "holmes",
            "targets": {"cartservice": "network", "frontend": "cpu"},
        }
    }
    monkeypatch.setattr(a, "binding", lambda: labels)
    jobs = a.q.design(labels)[0]
    result = {
        "jobs": jobs,
        "labels": labels,
        "papers": {"s": {"length": 100, "turn": 3, "sha": "c" * 64, "list": doc()}},
        "readings": {j: {"issue": "", "marks": [hit()]} for j in jobs},
    }
    copy = deepcopy(result)
    summary = a.derive(result)
    group = summary["groups"]["all"]
    assert group["n"] == 1 and group["targets"] == 2
    assert group["states"] == {"none": 1, "paired": 1}
    assert (
        group["arms"]["A"]["paired"] == 1 and group["arms"]["A"]["paired_overlap"] == 0
    )
    assert result == copy
    result["jobs"]["001"][1] = 2
    with pytest.raises(ValueError):
        a.derive(result)
