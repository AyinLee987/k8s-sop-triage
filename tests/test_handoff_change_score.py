"""Every claim has its own fate even if the whole report still fails."""

from fractions import Fraction

import pytest

from scripts import handoff_change_score as a

cart = [["cartservice"], "primary", "cpu"]
ad = [["adservice"], "secondary", "app"]
unsure = [["adservice"], "secondary", "unknown"]
truth = [
    {"object": {"name": "cartservice"}, "mechanism": "cpu", "decidable": True},
    {"object": {"name": "adservice"}, "mechanism": "app", "decidable": False},
]


def vote(x, y, extra=0):
    return {
        "extras": [extra, extra],
        "success": "yes" if x == y == "yes" and extra == 0 else "no",
        "causes": [dict.fromkeys(a.AXES, k) for k in (x, y)],
    }


def pair(before, after, left, right):
    item = {"job": ["311", "FL10-r2", "A", 1], **a.change.compare(before, after)}
    return a.inspect(item, left, right, truth)


def test_issue_on_a_different_service_is_not_a_hit():
    row = pair([cart, ad], [cart, unsure], vote("yes", "yes"), vote("no", "yes"))
    total = a.summary([row])
    assert total["warned"]["with_any_loss"] == 1
    assert total["hits"] == 0 and total["missed"] == 1
    assert total["reachable"] == 1 and total["random_mean"] == "1/2"
    assert total["outcomes"] == {"kept": 1}
    assert total["may_abstain"] == {"kept": 1}


def test_skipped_and_disputed_votes_are_distinct():
    rows = [
        pair([cart], None, vote("yes", "yes"), vote("no", "no")),
        pair([cart], [], vote("yes", "yes"), vote("split", "yes")),
        pair([cart], [], vote("yes", "yes"), vote("no", "yes")),
    ]
    total = a.summary(rows)
    assert total["lost"] == 3 and total["hits"] == 1 and total["skipped_losses"] == 2
    assert total["outcomes"] == {"loss": 1, "split": 1}
    assert total["random_mean"] == "1"


def test_mixed_revisions_and_mistaken_original():
    row = pair([cart, ad], [ad], vote("yes", "no"), vote("no", "yes"))
    assert row["whole"] == "absent"
    total = a.summary([row])
    assert total["targets"]["credit"] == {"loss": 1, "gain": 1}
    assert total["hits"] == 1 and total["totals"]["worse"] == 0
    assert not a.gate(total)
    false = pair(
        [[["cartservice"], "primary", "app"]], [], vote("yes", "no"), vote("no", "yes")
    )
    assert a.summary([false])["outcomes"] == {"unmatched": 1}


def test_double_counting_same_target_is_forbidden():
    rows = {"job": ["311", "FL10-r1", "A", 1], **a.change.compare([cart], [])}
    with pytest.raises(ValueError):
        a.inspect(rows, vote("yes", "yes"), vote("no", "yes"), [truth[0]] * 2)


def test_expectation_respects_original_and_release():
    rows = [
        {"job": [r, k, "A", 1], "pool": n, "alerts": [{}] * m, "reachable": l}
        for r, k, n, m, l in [
            ("313", "FL07", 3, 2, 0),
            ("313", "FL07", 2, 0, 1),
            ("311", "FL07", 1, 1, 1),
        ]
    ]
    assert a.within_origin(rows) == Fraction(7, 5)


def test_every_gate_is_required():
    good = {
        "hits": 2,
        "hit_cases": ["FL01", "FL02"],
        "alerts": 4,
        "lost": 4,
        "random_mean": "3/2",
    }
    assert a.gate(good)
    for change in (
        {"hit_cases": ["FL01"]},
        {"alerts": 5},
        {"lost": 5},
        {"random_mean": "2"},
    ):
        assert not a.gate({**good, **change})


def test_sealed_results_and_grouping_by_question():
    r = a.verified()
    t = r["all"]
    assert not r["advance"] and (t["alerts"], t["hits"], t["lost"]) == (44, 9, 10)
    assert t["random_mean"] == "143/24" and t["skipped_losses"] == 1
    groups = a.by_case(r["pairs"])
    assert len(groups) == 11 and len(r["originals"]) == 26
    assert groups["FL07"]["missed"] == 1 and groups["FL08"]["hits"] == 5
    assert sum(Fraction(x["random_mean"]) for x in groups.values()) == Fraction(143, 24)
    for field in ["alerts", "lost", "hits", "missed", "pool"]:
        assert sum(x[field] for x in groups.values()) == t[field]
