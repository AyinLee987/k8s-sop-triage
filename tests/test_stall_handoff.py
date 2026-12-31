import json

import pytest

from scripts import stall_handoff as t


def test_full_blind_packet():
    d = t.verified()
    items = d["tickets"]
    assert sorted(map(int, items)) == [1, 5, 13, 17, 21, 29, 37, 45, 49, 53, 61, 65]
    task = t.stage(items, d["front"])
    assert len(task.jobs) == 24 and len(set(task.prompts.values())) == 12
    for j, text in task.prompts.items():
        k, _, _ = task.jobs[j]
        assert json.loads(text.splitlines()[-1]) == items[k]["core"]
        assert all(
            s not in text
            for s in ("注入", "100毫秒", "PING", "暂停", "干预", "控制", "seq", "arm")
        )
    dummy = {(k, r): dict.fromkeys(t.CHOICES, "_") for k, r, _ in d["front"]}
    review = t.stage(items, d["back"], dummy)
    assert review.seal() == d["later"] and len(review.jobs) == 72
    for j, text in review.prompts.items():
        k, r, b = review.jobs[j]
        assert json.loads(text.splitlines()[-1]) == {
            **items[k]["core"],
            "此前登记": dummy[k, r],
            **items[k].get(b, {}),
        }


def test_no_free_text_in_marks():
    v = {
        "confirmed": "unknown",
        "check": "cart",
        "excluded": "none",
        "evidence": "example",
    }
    assert "evidence" not in t.mark(v)
    with pytest.raises(ValueError):
        t.mark({**v, "confirmed": "none"})
    with pytest.raises(ValueError):
        t.mark({**v, "check": "other"})
    with pytest.raises(ValueError):
        t.mark(v, True)
