"""The same observable prefix gets one choice, with no labels, branch weights, or grader feedback."""

import hashlib
import json
from copy import deepcopy

import pytest

from scripts import cart_replan_compare as compare
from scripts import cart_replan_session as driver

STOP = {"answer": {"unknown": True}}


def _tape(value, *, label="quote"):
    return {
        "source": label,
        "modes": {"shippingservice": "secret"},
        "pages": {
            "entry": {"reply": {"content": "same"}, "tagged": {"content": "same + hint"}},
            "open": {"reply": {"content": value}},
            "narrow": {"reply": {"content": "not enough"}},
            "shippingservice": {"reply": {"content": "current selector"}},
        },
    }


@pytest.fixture
def tapes():
    return [_tape("a"), _tape("b", label="probes"), _tape("a", label="conflict")]


@pytest.mark.parametrize("hint", [False, True])
def test_visible_prefixes_only_with_no_grader_feedback(tapes, hint):
    s = driver.Session(tapes, hint)
    first = s.observation()
    assert first["latest"] == ("same + hint" if hint else "same")
    assert set(first) == {"path", "instructions", "latest", "available"}
    s.submit({"read": "open"})
    chosen = {}
    for _ in range(2):
        view = s.observation()
        assert set(view) == {"path", "latest", "available"}
        assert "open" not in view["available"]
        assert view["path"]["entry"] == first["path"]["entry"]
        chosen[view["latest"]] = view["path"]["open"]
        s.submit({"read": "shippingservice"})
    assert set(chosen) == {"a", "b"}
    for _ in range(2):
        view = s.observation()
        assert view["latest"] == "current selector"
        assert view["path"]["open"] in chosen.values()
        assert view["available"] == []
        with pytest.raises(ValueError):
            s.submit({"read": "narrow"})
        s.submit(STOP)
    assert s.observation() == {"done": True}
    assert len(s.decisions) == 5
    assert s.results == dict.fromkeys(range(3), (("open", "shippingservice"), STOP["answer"]))
    restored = driver.replay(tapes, hint, s.decisions)
    assert restored.results == s.results
    with pytest.raises(ValueError):
        driver.replay(tapes, not hint, s.decisions)
    with pytest.raises(ValueError):
        s.submit(STOP)


def test_observations_do_not_depend_on_hidden_labels_order_or_duplicates(tapes):
    a = driver.Session(tapes, False)
    b = driver.Session([_tape("b"), _tape("a")], False)
    for action in ({"read": "open"}, STOP, STOP):
        assert a.observation() == b.observation()
        a.submit(action)
        b.submit(action)
    assert a.observation() == b.observation() == {"done": True}


def test_after_narrow_one_shared_choice_can_yield_different_evidence(tapes):
    s = driver.Session(tapes, True)
    s.submit({"read": "narrow"})
    s.submit({"read": "open"})
    evidence = []
    for _ in range(2):
        evidence.append(s.observation()["latest"])
        s.submit(STOP)
    assert set(evidence) == {"a", "b"}
    assert s.observation() == {"done": True}


def test_must_reach_all_leaves_before_grading(tapes):
    s = driver.Session(tapes, True)
    s.submit({"read": "open"})
    s.submit(STOP)
    with pytest.raises(ValueError):
        compare.evaluate(tapes, True, s.decisions)
    s.submit(STOP)
    result = compare.evaluate(tapes, True, s.decisions)
    assert result["miss"] == 1 and result["abstain"] == 2 and result["extra_reads"] == 3


@pytest.mark.parametrize(
    "bad",
    [{"read": "entry"}, {"read": "open"}, {"read": "open", **STOP}, {}, {"answer": 0}, {"read": []}],
)
def test_no_retries_unbound_actions_or_hidden_post_answer_queries(tapes, bad):
    s = driver.Session(tapes, False)
    s.submit({"read": "open"})
    before = deepcopy(s.observation())
    with pytest.raises(ValueError):
        s.submit(bad)
    assert s.observation() == before


def test_changed_initial_observation_rejected(tapes):
    tapes[0]["pages"]["entry"]["reply"]["content"] = "unexpected difference"
    with pytest.raises(ValueError):
        driver.Session(tapes, False)


def test_driver_rejects_stale_tokens_changes_to_capture_and_duplicate_fields(tapes, tmp_path, monkeypatch):
    source = tmp_path / "capture"
    ledger = tmp_path / "ledger"
    source.write_bytes(json.dumps({"tapes": tapes}).encode())
    monkeypatch.setattr(driver, "CAPTURE", hashlib.sha256(source.read_bytes()).hexdigest())
    first = driver.advance(source, True, ledger, "")
    assert not ledger.exists()
    token = first["path"]["entry"]
    body = json.dumps({"at": token, "read": "open"})
    driver.advance(source, True, ledger, body)
    old = ledger.read_bytes()
    for payload in [body, '{"at":0,"at":1}', "[]", "{", "x" * 2049]:
        with pytest.raises((ValueError, KeyError)):
            driver.advance(source, True, ledger, payload)
        assert ledger.read_bytes() == old
    source.write_bytes(source.read_bytes() + b"\n")
    with pytest.raises(ValueError):
        driver.advance(source, True, ledger, "")
