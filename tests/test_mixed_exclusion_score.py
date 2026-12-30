import pytest

from scripts import mixed_exclusion_score as s


def test_selection_evidence_and_usefulness_are_distinct():
    yes = s.score({"choice": "emailservice"}, ["11", "11"], "emailservice")
    other = s.score({"choice": "cartservice"}, ["11", "11"], "emailservice")
    assert yes["useful"] and other["useful"] and yes["target"] and not other["target"]
    assert s.compare(other, yes, "target") == "gain"
    assert s.compare(yes, other, "target") == "loss"
    assert s.compare(other, yes, "useful") == "both"


@pytest.mark.parametrize(
    ("votes", "status"),
    [
        (["11", "01"], "disagreement"),
        (["10", "10"], "insufficient"),
        (["11", "11"], "pass"),
    ],
)
def test_voting(votes, status):
    result = s.score({"choice": "frontend"}, votes, None)
    assert (
        result["state"] == status
        and result["useful"] == (status == "pass")
        and not result["target"]
    )


def test_missing_is_not_skip():
    skip = s.score({"choice": ""}, [], None)
    missing = s.score(None, [], None)
    assert skip["state"] == "skip" and missing["state"] == "missing"
    assert s.compare(missing, skip, "useful") == "missing"
    with pytest.raises(ValueError):
        s.score({"choice": ""}, ["11", "11"], None)


def test_anonymous_roster():
    x = {"panels": [{"abc": "01"}, {"abc": "10"}], "blind": {"abc": "003"}}
    assert s.readings(x) == {"003": ["01", "10"]}
    x["panels"][0]["abc"] = "1"
    with pytest.raises(ValueError):
        s.readings(x)

    x["panels"][0] = {}
    with pytest.raises(ValueError):
        s.readings(x)


def test_replay_and_note_pointer():
    data = s.check()
    report = data["summary"]
    assert not report["signal"]
    assert len(data["blind"]) == 57
    assert sum(m["pass"] for m in report["methods"].values()) == 38
    assert report["target_changes"] == {"neither": 4}
    names = s.m.design(s.m.selection())[1]
    for j, pointer in data["witness"].items():
        case, arm, rep = data["jobs"][j]
        order = s.m.order(names[case], rep)
        assert arm == "each" and order[pointer["slot"] - 1] == pointer["service"]
        assert pointer["choice"] == data["rows"][j]["marks"]["choice"]
    assert data["witness"]["047"]["service"] == "emailservice"
    assert data["witness"]["047"]["choice"] == "productcatalogservice"
    data["panels"][0].pop("177320f20b")
    with pytest.raises(ValueError):
        s.derive(data)
