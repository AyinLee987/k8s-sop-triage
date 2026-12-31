"""Exercise the offline page using only synthetic service choices."""

import json
from types import SimpleNamespace

import pytest

from scripts import enum_view as v


def _answer(service="left", dispatch="hold", votes=("", "")):
    return {
        "service": service,
        "dispatch": dispatch,
        "votes": list(votes),
        "evidence": "secret",
        "sha": "unpublished",
        "claim": None,
        "order": True,
        "mention": False,
    }


@pytest.fixture
def sample():
    rows = {k: {a: _answer() for a in v.score.ARMS} for k in v.score.CASES}
    truth = {k: {"service": "left", "fault": "hidden"} for k in rows}
    initial = {k: _answer("right") for k in rows}
    initial["q002"] = None
    rows["q001"]["A1"] = None
    rows["q002"]["B1"] = _answer(None, "send", ("left", "left"))
    rows["q003"]["A2"] = _answer("right", "send", ("left", "left"))
    rows["q004"]["B2"] = _answer("right", "hold", ("left", None))
    rows["q005"]["B2"] = _answer("left", "send", ("left", "right"))
    return rows, truth, initial, v.score.score(rows, truth)["all"]


def test_frames_link_verified_projections_without_disclosing_evidence(
    sample, monkeypatch
):
    rows, truth, initial, totals = sample
    s = v.scoring
    current = {"read": {"part": "packet"}}
    previous = {"truth": truth}
    monkeypatch.setattr(
        v.h, "get", {s.DOC: current, s.previous.DOC: previous}.__getitem__
    )
    monkeypatch.setattr(s, "DIGEST", v.h.digest(current))
    monkeypatch.setattr(s.previous, "DIGEST", v.h.digest(previous))
    monkeypatch.setattr(s, "verified", lambda: {"score": {"all": totals}})
    monkeypatch.setattr(s.p, "verified", lambda: ("plan", "replies"))
    monkeypatch.setattr(s.e, "verified", lambda: {"services": ["left", "right"]})
    monkeypatch.setattr(s.s, "inputs", lambda: "pages")
    monkeypatch.setattr(s.s, "verified", lambda: {"first": "initial"})
    monkeypatch.setattr(s.s, "selection", lambda *_: (initial, None))

    def link(plan, part, records, services):
        assert (plan, part, records, services) == (
            "plan",
            "packet",
            "replies",
            ["left", "right"],
        )
        return rows

    monkeypatch.setattr(s.p, "link", link)
    data = v.frames()
    assert data.keys() == {"cases"}
    cases = data["cases"]
    assert len(cases) == 90 and list(cases) == sorted(rows)
    assert sum(c["known"] for c in cases.values()) == 9
    assert cases["q001"]["known"] and cases["q001"]["target"] == "left"
    assert cases["q001"]["first"] == {"service": "right", "dispatch": "hold"}
    assert cases["q002"]["first"] is None
    assert cases["q001"]["entries"]["A1"] is None
    assert cases["q002"]["entries"]["B1"] == {
        "service": None,
        "dispatch": "send",
        "votes": ["left", "left"],
    }
    assert cases["q004"]["entries"]["B2"]["votes"] == ["left", None]
    for case in cases.values():
        assert case.keys() == {"target", "known", "first", "entries"}
        assert list(case["entries"]) == list(v.score.ARMS)
        for entry in case["entries"].values():
            assert entry is None or entry.keys() == {"service", "dispatch", "votes"}
    assert not any(x in json.dumps(data) for x in ("secret", "unpublished", "hidden"))
    current["read"]["part"] = "changed"
    with pytest.raises(ValueError):
        v.frames()


@pytest.mark.parametrize("arm", v.score.ARMS)
@pytest.mark.parametrize(
    "field", ["hits", "wrong_send", "missing", "invalid", "conflict"]
)
def test_arm_counts_checked(sample, arm, field):
    sample[-1]["sources"][arm][field] += 1
    with pytest.raises(ValueError):
        v.project(*sample)


@pytest.mark.parametrize("round_id", ["1", "2"])
@pytest.mark.parametrize("field", ["gain", "loss", "gain_cases", "loss_cases"])
def test_round_counts_and_case_identity_checked(sample, round_id, field):
    sample[-1]["rounds"][round_id][field] = ["q090"] if field.endswith("_cases") else 9
    with pytest.raises(ValueError):
        v.project(*sample)


def test_reject_dropped_case_and_require_one_safe_data_slot(sample, monkeypatch):
    data = v.project(*sample)
    del sample[0]["q090"]
    with pytest.raises(ValueError):
        v.project(*sample)
    data["cases"]["q001"]["target"] = "</script>"
    monkeypatch.setattr(v, "TEMPLATE", SimpleNamespace(read_text=lambda **_: v.TOKEN))
    encoded = v.render(data)
    assert "<" not in encoded and json.loads(encoded) == data
    monkeypatch.setattr(
        v, "TEMPLATE", SimpleNamespace(read_text=lambda **_: v.TOKEN * 2)
    )
    with pytest.raises(ValueError):
        v.render(data)
