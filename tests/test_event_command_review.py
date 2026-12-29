"""Simulated event rows only."""

from collections import Counter

import pytest

from scripts import event_command_review as d


@pytest.fixture()
def pod():
    events = [
        {
            "kind": "Event",
            "metadata": {"uid": key, "name": name},
            "involvedObject": {"uid": uid},
        }
        for key, name, uid in (
            ("a", "p.a", "pod-1"),
            ("b", "p.b", "pod-1"),
            ("c", "p.c", "pod-2"),
        )
    ]
    return {"resources": {"events": events}}, "prior prompt", {"a", "b"}, "p", "pod-1"


def test_only_the_last_check_reveals_the_cue():
    keys = ["0" * 16, "1" * 16, "2" * 16]
    a, x = d.task("t", "normal", keys)
    b, y = d.task("t", "tip", keys)
    assert a == b and x[0] == y[0] and x[2] == y[2]
    assert d.TIP not in a and d.TIP not in str(x)
    assert y[1]["text"].replace(d.TIP, "") == x[1]["text"]
    assert d.LAST not in a and d.LAST not in str(y[:2])
    assert Counter(d.design().values()) == {
        (k, r, arm): 1
        for k in d.audit.FROZEN
        for r in d.ROLES
        for arm in ("normal", "tip")
    }


def test_full_list_returns_target_but_includes_other_generations(pod):
    full = d.simulate(pod, {"command": "events"})
    assert full["all"] and not full["exact"] and full["other"] == 1
    only = d.simulate(pod, {"command": "events", "include": "pod-1"})
    assert only["exact"] and only["got"] == 2 and only["uid_filter"]
    few = d.simulate(pod, {"command": "events", "take": 1})
    assert few["valid"] and not few["all"]
    wrong = d.simulate(pod, {"command": "events p"})
    assert not wrong["valid"] and wrong["named_pod"]


def test_single_event_is_an_intentional_exact_name_control(pod):
    control = pod[0], "query", {"a"}, "p.a", None
    assert d.simulate(control, {"command": "events p.a"})["exact"]
    assert d.simulate(control, {"command": "events"})["other"] == 2
    assert not d.simulate(control, {"command": "events p.a"})["named_pod"]


def test_malformed_candidate_is_never_rewritten():
    assert d.decode('{"command":"events"}\n依据') == {"command": "events"}
    for broken in (
        "not json\n依据",
        '{"command":"x","command":"events"}\n说明',
        "{}",
        "[]\n说明",
    ):
        assert d.decode(broken) is None


def test_frozen_trial_has_no_first_error_to_recover():
    data = d.h.get(d.FILE)
    scores = d.summarize(data)
    assert scores["actual"]["sessions"] == 12
    for key, row in scores.items():
        if key == "actual":
            continue
        size = 4 if key.startswith("pod") else 2
        assert row["valid_session"] == size
        assert row["reported"] == 0
        for i in (1, 2, 3):
            assert row[f"exact_{i}"] == size
            assert row[f"other_{i}"] == row[f"named_pod_{i}"] == 0
        assert row["fixed_2"] == row["lost_2"] == row["fixed_3"] == row["lost_3"] == 0
    data["01"]["reads"][0]["got"] = 0
    with pytest.raises(ValueError):
        d.summarize(data)
