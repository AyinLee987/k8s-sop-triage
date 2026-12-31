"""R330. A synthetic score and projection exercise all page states without archives."""

import json
from types import SimpleNamespace

import pytest

from scripts import option_view as v


def _answer(service="alpha", dispatch="hold", claim=None, votes=("", "")):
    return {
        "service": service,
        "dispatch": dispatch,
        "claim": claim,
        "mention": claim is not None,
        "votes": list(votes),
        "order": True,
        "sha": "unused",
        "evidence": "discard me",
        "span": None,
    }


@pytest.fixture
def frozen():
    truth = {f"q{i:03}": {"service": "beta", "fault": "hidden"} for i in range(1, 91)}
    rows = {k: {a: _answer() for a in v.score.ORIGINS} for k in truth}
    rows["q001"]["first"] = None
    rows["q002"]["plain"] = _answer(dispatch="send", votes=(None, ""))
    rows["q003"]["extra"] = _answer(claim="beta", votes=("beta", ""))
    rows["q004"]["S"] = _answer(claim="beta", votes=("beta", "beta"))
    rows["q005"]["E"] = _answer("beta", claim="alpha", votes=("alpha", "alpha"))
    rows["q006"]["S"] = _answer(claim="beta", votes=("beta", "beta"))
    fixes = {
        ("q004", "S"): {
            "generic": _answer(dispatch="send"),
            "verified": _answer("beta"),
        },
        ("q005", "E"): {"generic": None, "verified": None},
    }
    result = {
        "checks": v.scoring.exceptions(rows, truth, fixes),
        "score": v.score.score(rows, truth, fixes),
    }
    return rows, truth, result, [list(k) for k in fixes]


def test_frames_expose_only_whitelisted_values_and_keep_absences(frozen, monkeypatch):
    rows, truth, result, selection = frozen
    previous = {"truth": truth}
    monkeypatch.setattr(v.scoring, "verified", lambda: result)
    monkeypatch.setattr(
        v.scoring.f, "verified", lambda: ({"selection": selection}, rows)
    )
    monkeypatch.setattr(v.scoring.queue_score, "DIGEST", v.h.digest(previous))
    monkeypatch.setattr(v.h, "get", lambda _: previous)
    data = v.frames()
    assert data.keys() == {"cases"}
    cases = data["cases"]
    assert len(cases) == 90
    assert cases["q001"].keys() == {"entries", "known", "target"}
    assert cases["q001"]["known"] is True and cases["q002"]["known"] is False
    assert cases["q001"]["entries"]["first"] is None
    assert cases["q002"]["entries"]["plain"]["votes"] == [None, ""]
    assert cases["q003"]["entries"]["extra"]["eligible"] is False
    assert cases["q004"]["entries"]["S"] == {
        "service": "alpha",
        "dispatch": "hold",
        "mention": True,
        "claim": "beta",
        "votes": ["beta", "beta"],
        "eligible": True,
        "review": {
            "generic": {
                "service": "alpha",
                "dispatch": "send",
                "mention": False,
                "claim": None,
            },
            "verified": {
                "service": "beta",
                "dispatch": "hold",
                "mention": False,
                "claim": None,
            },
        },
    }
    assert cases["q005"]["entries"]["E"]["review"] == {
        "generic": None,
        "verified": None,
    }
    assert cases["q006"]["entries"]["S"]["eligible"] is True
    assert cases["q006"]["entries"]["S"]["review"] is None
    for item in cases.values():
        assert item["target"] == "beta"
        assert list(item["entries"]) == list(v.score.ORIGINS)
        for record in item["entries"].values():
            if record:
                assert record.keys() == {
                    "service",
                    "dispatch",
                    "mention",
                    "claim",
                    "votes",
                    "eligible",
                    "review",
                }
    encoded = json.dumps(data)
    assert all(
        x not in encoded
        for x in ("unused", "discard me", "hidden", "span", "sha", "order")
    )
    previous["truth"]["q003"]["fault"] = "changed"
    with pytest.raises(ValueError):
        v.frames()


@pytest.mark.parametrize("origin", v.score.ORIGINS)
@pytest.mark.parametrize("metric", ["hits", "wrong_send", "eligible", "reviewed"])
def test_counts_must_match_all_frozen_origins(frozen, origin, metric):
    frozen[2]["score"]["all"]["sources"][origin][metric] += 1
    with pytest.raises(ValueError):
        v.project(*frozen)


def test_reject_incomplete_roster_and_stale_selection(frozen):
    rows, truth, result, keys = frozen
    with pytest.raises(ValueError):
        v.project(rows, truth, result, keys[:-1])
    with pytest.raises(ValueError):
        v.project(rows, truth, result, keys + keys[:1])
    del rows["q090"], truth["q090"]
    with pytest.raises(ValueError):
        v.project(*frozen)


def test_crosscheck_selected_arm_and_missing_fallback(frozen):
    result = frozen[2]
    item = next(x for x in result["checks"] if x["case"] == "q004")
    item["review"]["generic"]["dispatch"] = "hold"
    with pytest.raises(ValueError):
        v.project(*frozen)
    item["review"]["generic"]["dispatch"] = "send"
    result["score"]["all"]["sources"]["E"]["selected"]["verified"]["hits"] = 0
    with pytest.raises(ValueError):
        v.project(*frozen)


def test_safe_inline_json_and_one_placeholder(monkeypatch):
    data = {"cases": {"q001": "</script>"}}
    monkeypatch.setattr(v, "TEMPLATE", SimpleNamespace(read_text=lambda **_: v.TOKEN))
    encoded = v.render(data)
    assert "<" not in encoded and json.loads(encoded) == data
    for bad in ("", v.TOKEN * 2):
        monkeypatch.setattr(
            v, "TEMPLATE", SimpleNamespace(read_text=lambda bad=bad, **_: bad)
        )
        with pytest.raises(ValueError):
            v.render(data)
