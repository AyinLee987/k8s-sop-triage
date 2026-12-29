"""Two-phase preflight should never execute a draft or expose the outcome in its acknowledgement."""

import json
from collections import Counter, defaultdict

import monitor_restore_index as idx
import pytest

from scripts import monitor_revision as t


def test_frozen_initial_message_and_feedback_blinding():
    slots, packets, seal = t.prepare()
    assert seal == t.LOCK
    groups = defaultdict(dict)
    for k, (c, f, b, a) in slots.items():
        rec = packets[k]
        assert c not in rec["input"]["prompt"]
        assert not any(
            s in rec["replies"][0]
            for s in ("same", "count_min", "rank_min", "verified")
        )
        groups[c, f, b][a] = rec
    assert len(groups) == 28
    for group in groups.values():
        assert sorted(group) == list("ABC")
        assert len({t.h.digest(item["input"]) for item in group.values()}) == 1
        assert len({t.h.digest(item["replies"][1:]) for item in group.values()}) == 1
        assert len({item["replies"][0] for item in group.values()}) == 3
    assert Counter(v["status"] for v in t.material().values()) == {
        "enough": 11,
        "impossible": 5,
        "open": 6,
    }


def test_non_monotone_input_and_changed_identity_fail_closed():
    orig = {"key": ("order_ok", 123, "a")}
    assert idx.difference(orig, {**orig, "other": ("other_5xx", 180, "b")}) == [
        1,
        0,
        1,
        1,
    ]
    for malformed in ({}, {"key": ("order_ok", 123, "changed")}):
        with pytest.raises(ValueError):
            idx.difference(orig, malformed)


def request(folder, packet, number):
    return t.reader.protocol().respond(
        {
            "id": 1,
            "method": "tools/call",
            "params": {"name": "receipt", "arguments": {"issued": number}},
        },
        folder,
        packet["replies"],
    )["result"]


@pytest.mark.parametrize("reverse", [False, True])
@pytest.mark.parametrize("arm", list("ABC"))
def test_draft_and_commit_have_different_effects(tmp_path, arm, reverse):
    r = t.material()["FV07-r3", 17]
    packet = t.packet(r, reverse, arm)
    order = [row[0] for row in t.menu(r, reverse)]
    result = request(tmp_path, packet, order.index(18) + 1)
    assert (
        not result["isError"] and result["content"][0]["text"] == packet["replies"][0]
    )
    answer = request(tmp_path, packet, order.index(53) + 1)
    assert json.loads(answer["content"][0]["text"]) == {
        "verified": 162,
        "count_min": 36,
        "rank_min": 38,
    }
    assert request(tmp_path, packet, 1)["isError"]


def test_stop_is_an_explicit_noop(tmp_path):
    r = t.material()["FV07-r3", 17]
    packet = t.packet(r, False, "A")
    assert not request(tmp_path, packet, 1)["isError"]
    result = request(tmp_path, packet, 8)
    assert json.loads(result["content"][0]["text"]) == {
        "verified": 152,
        "count_min": 34,
        "rank_min": 36,
    }


def test_invalid_draft_cannot_unlock_a_final_state(tmp_path):
    p = t.packet(t.material()["FV07-r3", 17], False, "A")
    assert request(tmp_path, p, True)["isError"]
    assert request(tmp_path, p, 1)["isError"]
