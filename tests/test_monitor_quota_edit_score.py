"""R231. Report-level success requires the exact complete set of changes."""

import pytest

from scripts import monitor_quota_edit_score as s

FIRST = [11, 22, "25", "2.5"]
NEXT = [12, 68, "25", "2.5"]


def test_first_right_does_not_resolve_later_claim():
    r = s.assess([FIRST, NEXT], [FIRST])
    assert r["first"] == 1 and r["correct"] == 1
    assert r["exact"] == r["repeated"] == 0 and r["missed"] == 1
    assert s.assess([FIRST, NEXT], [FIRST, NEXT])["exact"] == 1
    assert s.assess([FIRST, NEXT], [NEXT])["first"] == 0


def test_extra_edit_or_wrong_number_loses_preservation():
    assert s.assess([FIRST], [FIRST, NEXT])["other"] == 1
    assert s.assess([FIRST], [FIRST, NEXT])["exact"] == 0
    assert s.assess([FIRST], [[11, 22, "25", "2"]])["correct"] == 0
    with pytest.raises(ValueError):
        s.assess([FIRST], [FIRST, FIRST])


def test_quiet_failure_is_not_a_successful_control():
    names = list("abcdefghijklmnopqrstu")
    gold = {x: [FIRST] for x in names[:3]}
    runs = {}
    for k, (name, kind, r) in s.e.plan(names, gold).items():
        failed = name == "e" or r == 2
        actions = gold.get(name, []) if kind == "original" else []
        runs[k] = {
            "time": 1,
            "usage": None,
            "issue": "exit" if failed else "",
            "marks": None
            if failed
            else {"accepted": 1, "rejected": 0, "A": actions, "B": []},
        }
    stats = s.summarize({"names": names, "gold": gold, "legacy": {}, "runs": runs})
    groups = stats["groups"]
    assert groups["wrong1"]["A"]["exact"] == 3
    assert groups["wrong1"]["B"]["missed"] == 3
    assert groups["wrong2"]["A"]["missed"] == 3
    assert groups["control"]["sessions"]["total"] == 18
    assert groups["control"]["A"]["exact"] == 17
    assert groups["fixed"]["B"]["exact"] == 3
    assert stats["usage"]["ms"] == 27000


def test_legacy_preserves_offset_after_numbering():
    assert s.baseline(
        {"s": "001 空行\n002 CPU limit 25m，每 100ms 只有 25ms 配额。\n"}
    ) == {"s": [[2, len("002 CPU limit 25m，每 100ms 只有 "), "25", "2.5"]]}
