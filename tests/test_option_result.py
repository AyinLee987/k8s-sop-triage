from copy import deepcopy

import pytest

from scripts import option_result as r

SERVICES = ["abc", "def", "ghi"]


def record():
    return {
        "service": "abc",
        "dispatch": "hold",
        "mention": True,
        "order": True,
        "sha": "a" * 64,
        "claim": "def",
        "span": [0, 3],
    }


def example():
    selected = [["q102", "E"]]
    jobs = r.f.jobs(selected)
    plan = {"selection": selected, "jobs": jobs, "seal": {"tag": "ok"}}
    part = {
        "jobs": deepcopy(jobs),
        "seal": deepcopy(plan["seal"]),
        "records": {
            j: {"issue": "", "marks": record(), "usage": [2, 1, 1]} for j in jobs
        },
    }
    return plan, part


def test_no_repairs():
    plan = {"jobs": {}, "selection": [], "seal": {}}
    assert r.unpack(plan, {**plan, "records": {}}, SERVICES) == {}


def test_missing_reply_is_explicit():
    plan, part = example()
    part["records"]["002"].update(issue="exit", marks=None, usage=None)
    replies = r.unpack(plan, part, SERVICES)
    which = part["jobs"]["002"][-1]
    assert replies["q102", "E"][which] is None
    assert replies["q102", "E"][part["jobs"]["001"][-1]] == record()


@pytest.mark.parametrize(
    "bad",
    [
        {"service": "bad"},
        {"claim": "abc"},
        {"span": [0, 2]},
        {"span": [-2, 1]},
        {"claim": None},
        {"mention": False},
        {"dispatch": "unknown"},
        {"sha": "not digest"},
        {"order": 0},
        {"claim": "bad"},
    ],
)
def test_bad_reply(bad):
    plan, part = example()
    part["records"]["002"]["marks"].update(bad)
    with pytest.raises(ValueError):
        r.unpack(plan, part, SERVICES)


@pytest.mark.parametrize("bad", ["selection", "receipt", "jobs", "seal"])
def test_mismatched_repairs(bad):
    plan, part = example()
    if bad == "selection":
        plan["selection"] = []
    elif bad == "receipt":
        part["records"].pop("002")
    elif bad == "jobs":
        part["jobs"]["001"][-1] = part["jobs"]["002"][-1]
    else:
        part["seal"] = {}
    with pytest.raises(ValueError):
        r.unpack(plan, part, SERVICES)


@pytest.mark.parametrize(
    "claim,a,b,state",
    [
        ("def", "def", "def", "both"),
        ("def", "ghi", "ghi", "different"),
        ("def", None, "", "missing_vote"),
        ("def", "def", "", "split"),
        ("def", "", "", "rule_only"),
        (None, "ghi", "ghi", "readers_only"),
        (None, "", "", "neither"),
    ],
)
def test_reading(claim, a, b, state):
    assert r.classify({"claim": claim, "votes": [a, b]}) == state
    assert r.classify(None) == "missing_answer"


def test_details_keep_first_and_missing_without_prose():
    plan, part = example()
    fixes = r.unpack(plan, part, SERVICES)
    answer = {**record(), "votes": ["def"] * 2, "evidence": "not exported"}
    negative = {
        **answer,
        "votes": [""] * 2,
        "claim": None,
        "span": None,
        "mention": False,
    }
    group = {
        "first": answer,
        "plain": None,
        "extra": negative,
        "S": {**negative, "mention": True},
        "E": answer,
    }
    result = r.exceptions({"q102": group}, {"q102": {"service": "def"}}, fixes)
    assert [x["origin"] for x in result] == ["first", "plain", "S", "E"]
    assert result[0]["initial_claim"] is None and result[-1]["initial_claim"] == "def"
    assert result[1]["agreement"] == "missing_answer"
    assert result[-1]["review"]["generic"]["service"] == "abc"
    assert result[-1]["eligible"]
    assert "not exported" not in r.h.encode(result)
