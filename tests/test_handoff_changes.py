"""A list item can change during review without proving that it was wrong."""

import pytest

from scripts import handoff_changes as a

cart = [["cartservice"], "primary", "cpu"]
ad = [["adservice"], "secondary", "app"]
unknown = [["adservice"], "secondary", "unknown"]


def test_mark_the_precise_item_even_with_an_unrelated_change():
    after = [unknown, cart, [["frontend"], "primary", "network"]]
    witness = a.compare([cart, ad, ad], after)
    assert witness["changed"] and not witness["role_only"]
    assert witness["items"] == [
        {
            "service": "adservice",
            "kind": "app",
            "old": [2, 3],
            "new": [1],
            "state": "unknown",
        },
        {
            "service": "cartservice",
            "kind": "cpu",
            "old": [1],
            "new": [2],
            "state": "kept",
        },
    ]
    assert a.compare([ad], [cart])["items"][0]["state"] == "removed"
    changed = [[["adservice"], "primary", "config"], unknown]
    assert a.compare([ad], changed)["items"][0]["state"] == "different"
    assert a.compare([ad], changed + [ad])["items"][0]["state"] == "kept"


def test_reordering_role_changes_and_new_certainty_are_separate():
    assert not a.compare([cart, ad], [ad, cart])["changed"]
    change = a.compare([ad], [[ad[0], "primary", ad[2]]])
    assert change["role_only"] and change["items"][0]["state"] == "kept"
    assert a.compare([unknown], [ad])["items"] == []
    assert a.compare([ad], [])["items"][0]["new"] == []


@pytest.mark.parametrize(
    ("bad", "state"),
    [
        (None, "missing"),
        ([cart, [[], None, "app"]], "object"),
        ([[["adservice", "cartservice"], "primary", "cpu"]], "object"),
        ([[cart[0], "primary", None]], "mechanism"),
    ],
)
def test_ambiguous_rows_abstain_on_the_whole_pair(bad, state):
    for left, right in ((bad, [ad]), ([ad], bad)):
        assert a.compare(left, right) == {"skip": state}


def test_invalid_labels_are_not_public():
    with pytest.raises(ValueError):
        a.compare([[["other"], "primary", "cpu"]], [])


def test_three_distinct_cohorts_and_one_comparison_per_revision():
    jobs = {r: a.roster(r) for r in a.SOURCES}
    assert {r: len(ks) for r, ks in jobs.items()} == {"287": 35, "311": 75, "313": 42}
    assert sum(a != "original" for keys in jobs.values() for _, a, _ in keys) == 126
    with pytest.raises(ValueError):
        a.project([])


def test_replay_sealed_alerts():
    rows = a.checked()
    assert (
        a.h.digest(rows)
        == "fbf3bf24f45c998fe8935c66fe1c3f8d79890a1f7704f3428025f9ac62d6429a"
    )
    assert len(rows) == 126 and sum(bool(x["skip"]) for x in rows) == 16
    assert sum(c["state"] != "kept" for x in rows for c in x.get("items", [])) == 44
