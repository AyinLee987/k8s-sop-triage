from scripts import option_result as z
from scripts import option_view as view


def test_published_replays():
    result = z.verified()
    assert sum(row["calls"] for row in result["usage"].values()) == 286
    assert all(row["issues"] == {} for row in result["usage"].values())
    pairs = result["contrast"]["S_to_E"]
    assert (pairs["paired"], pairs["changed"]) == (90, 7)
    assert (pairs["hits"]["left_only"], pairs["hits"]["right_only"]) == (4, 3)
    assert pairs["wrong_send"]["both"] == 2
    assert not any(result["score"]["advance"].values())
    assert view.render(view.frames()) == view.PAGE.read_text(encoding="utf8")


def test_diagnostic_replay_is_separate_from_frozen_gate():
    result = z.verified()
    assert result["score"]["other"]["new"]["selected"]["direct"]["n"] == 0
    assert result["score"]["all"]["new"]["selected"]["direct"]["n"] == 1
    entries = result["checks"]
    inspected = [x for x in entries if x["review"]]
    assert len(inspected) == 3 and all(x["known"] for x in inspected)
    assert all(x["claim"] == x["target"] for x in inspected)
    assert (
        sum(x["review"]["verified"]["service"] == x["target"] for x in inspected) == 1
    )
    assert not any(x["review"]["generic"]["service"] == x["target"] for x in inspected)
    for group in ("S", "E"):
        assert result["score"]["all"]["sources"][group]["order"] == 90


def test_exploratory_reader_only_audit():
    from scripts import option_audit as post

    x = post.describe(view.frames()["cases"])
    assert x["outside_development"] == ["q022", "q046", "q058", "q065", "q079"]
    assert set(x["cases"]) == set(x["outside_development"]) | {"q027"}
    for k, state in x["status"].items():
        assert state == (
            "already_flagged" if k in ("q027", "q065") else "initially_correct"
        )
    for a in ("S", "E"):
        assert x["sources"][a]["after"] == 85
        assert not x["sources"][a]["loss"]


def test_exploratory_audit_keeps_sends_and_charges_harm():
    from scripts import option_audit as post

    sample = {"service": "a", "dispatch": "hold", "votes": ["b", "b"]}
    entries = {"first": None, "S": sample, "E": {**sample, "dispatch": "send"}}
    x = post.describe({"id": {"target": "a", "known": False, "entries": entries}})
    assert x["sources"]["S"]["loss"] == ["id"] and x["sources"]["S"]["after"] == 0
    assert x["sources"]["E"]["selected"] == [] and x["sources"]["E"]["after"] == 1
    assert x["status"] == {"id": "missing"}
    assert post.readout({**sample, "votes": ["b", "c"]}) is None
