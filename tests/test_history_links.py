import pytest

from scripts import history_links as links


def marks(service="cartservice", state="absent"):
    i = {"service": service, "early": [0, 10], "current": [12, 22], "state": state}
    return {"declared": [], "items": [i, i.copy()]}


def test_merge_duplicate_references():
    pairs = [["cart_error", "prior", [1, 2], [1]]]
    assert links.matched(pairs, marks(), marks()) == [2, 1]
    with pytest.raises(ValueError):
        links.matched(pairs * 2, marks(), marks())


@pytest.mark.parametrize(
    "invalid",
    [None, marks("adservice"), marks(state="unclear"), marks(state="present")],
)
def test_requires_two_supported_matching_absences(invalid):
    with pytest.raises(ValueError):
        links.matched([["cart_slow", "secondary", [1], [1]]], marks(), invalid)


def test_missing_quote_cannot_match():
    record = marks()
    record["items"][0]["early"] = None
    with pytest.raises(ValueError):
        links.matched([["cart_error", "prior", [1], [2]]], record, marks())


def test_both_authors_share_one_scene():
    s = links.screen
    plan = s.design({(c, a) for c in s.CASES for a in s.old.AUTHORS.values()})
    audit = {slot: {"marks": marks()} for slot in plan}
    comparison = {
        k: [["cart_error", "prior", [1], [1]]]
        for k, (case, _, rep) in plan.items()
        if case == "FL01" and rep == 1
    }
    ledger = links.reference(audit, comparison)
    result = links.count(ledger)
    assert result["drafts"] == 2 and result["scenes"] == 1
    ledger["02"]["case"] = "FT01"
    with pytest.raises(ValueError):
        links.count(ledger)
