"""Balance synthetic tasks and enforce strict scoring before collecting answers."""

from collections import Counter
from copy import deepcopy

import drift_prompt_trial as study
import pytest

from triage import drift_prompt, holmes_io


def _perfect():
    packets, key = study.packets(3)
    replies = {ticket: deepcopy(goal) for ticket, (_, _, goal) in key.items()}
    return packets, key, replies


def test_paired_records_have_only_the_intended_differences():
    packets, key, replies = _perfect()
    paired = {}
    for ticket_set in packets.values():
        rows = ticket_set["cases"]
        assert len(rows) == 6 and len({key[t][1][0] for t in rows}) == 6
        assert Counter(key[t][2]["finding"] for t in rows) == {"enough": 2, "gap": 2, "conflict": 2}
        assert len({key[t][0] for t in rows}) == 1
        for ticket, h in rows.items():
            arm, (k, side), _ = key[ticket]
            assert h[0]["role"] == "user"
            assert h[-4]["role"] == "assistant"
            ids = [q["id"] for q in h[-4]["tool_calls"]]
            assert ids == [r["tool_call_id"] for r in reversed(h[-3:])]
            assert set(holmes_io.completed_tools(h)[0]) >= set(ids)
            assert sum(drift_prompt._MARK in str(m) for m in h) == (2 if arm == "noted" else 0)
            paired[k, side, arm] = h
    assert len(paired) == 24
    for k in range(6):
        for arm in ("plain", "noted"):
            a, b = paired[k, 0, arm], paired[k, 1, arm]
            assert a[0] != b[0] and a[1:] == b[1:]
        for side in (0, 1):
            plain, noted = paired[k, side, "plain"], deepcopy(paired[k, side, "noted"])
            for m in noted[-3:]:
                m["content"] = m["content"].split("\n\n" + drift_prompt._MARK)[0]
            assert plain == noted
    assert not study.evaluate(key, replies)["advance"]


def test_transition_and_no_discard_conditions():
    _, key, replies = _perfect()
    plain = [t for t in replies if key[t][0] == "plain"]
    for t in plain[:2]:
        replies[t]["issued"] += 1
    assert study.evaluate(key, replies)["advance"]
    good = next(t for t in replies if key[t][0] == "noted" and replies[t]["action"] == "use")
    replies[good]["action"] = "window"
    assert not study.evaluate(key, replies)["advance"]
    assert study.evaluate(key, replies)["scores"]["noted"]["discarded"] == 1


@pytest.mark.parametrize("error", ["omitted", "missing", "wrong_type", "unknown", "field"])
def test_eligibility_and_auxiliary_counts(error):
    _, key, replies = _perfect()
    row = next(iter(replies.values()))
    if error == "omitted":
        row["omitted"] += 1
        scores = study.evaluate(key, replies)["scores"]
        assert sum(r["primary"] for r in scores.values()) == 24
        assert sum(r["strict"] for r in scores.values()) == 23
        return
    if error == "wrong_type":
        row["issued"] = True
    elif error == "unknown":
        row["action"] = "made_up"
    elif error == "missing":
        replies.popitem()
    else:
        row.pop("turn")
    with pytest.raises(ValueError):
        study.evaluate(key, replies)
