"""Frozen synthetic answer pools and budgets. No private learning files."""

import json
from copy import deepcopy
from pathlib import Path

import pytest

from scripts import review_retry as replay


def _pool(*cases):
    screens, labels = {}, {}
    for q, (groups, verdicts) in enumerate(cases):
        for i, (group, passed) in enumerate(zip(groups, verdicts, strict=True)):
            name = f"FL{q + 1:02d}-r{i + 1}.json"
            screens[name] = {
                "group": group,
                "priority": group in ("tools", "syntax"),
                "total_tokens": 1 << (q * 3 + i),
            }
            labels[name] = {"passed": passed, "extra": not passed}
    return screens, labels


@pytest.fixture
def sample():
    return _pool(
        (("tools", "none", "tools"), (False, True, False)),
        (("syntax", "tools", "none"), (True, False, False)),
        (("none", "tools", "tools"), (True, True, False)),
    )


def _report(screens, labels):
    return replay._evaluate(screens, replay.freeze(screens), labels)


def _one(report, policy="clear", cap=2, order="123"):
    (row,) = [p for p in report["plans"] if (p["policy"], p["cap"], p["order"]) == (policy, cap, order)]
    return row


def test_count_every_started_investigation_even_when_kept_answer_is_earlier(sample):
    before = deepcopy(sample)
    report = _report(*sample)
    assert sample == before
    assert len(report["plans"]) == 24 and report["total_tokens"] == 511
    row = _one(report)
    assert (row["seen"], row["tokens"], row["first_tokens"]) == (5, 91, 73)
    assert row["first"] == {"passed": 2, "extra": 1, "passed_final": 1}
    assert row["selected"] == {"passed": 3, "extra": 0, "passed_final": 2}
    assert row["latest"] == {"passed": 2, "extra": 1, "passed_final": 2}
    assert (row["recovered"], row["regressed"], row["replaced"], row["exhausted"]) == (1, 0, 1, 1)
    assert row["same_pool"] == {"choices": 4, "sum_passed": 8, "better": 0, "equal": 1, "worse": 3}
    assert row["oracle"] == 3
    assert _one(report, order="132")["tokens"] == 1 + 4 + 8 + 32 + 64
    row = _one(report, cap=3)
    assert (row["seen"], row["tokens"], row["exhausted"]) == (6, 123, 0)
    assert row["recovered"] == row["regressed"] == 1
    assert row["selected"]["passed"] == row["first"]["passed"]
    assert row["same_pool"]["choices"] == 6
    assert row["oracle"] == 3 and row["same_pool"]["better"] == 1


def test_compare_all_equal_depth_allocations_to_latest_not_the_fallback(sample):
    # Retry questions {1,2}, {1,3}, {2,3}. Totals 91, 203, 217. Last
    # answers pass on 2, 3 and 1 respectively. The fallback passes on 3.
    alloc = _one(_report(*sample))["allocation_latest"]
    assert alloc == {
        "same_counts": {"choices": 3, "sum_passed": 6, "better": 1, "equal": 1, "worse": 1},
        "within_tokens": {"choices": 1, "sum_passed": 2, "better": 0, "equal": 1, "worse": 0},
        "min_tokens": 91,
        "max_tokens": 217,
    }
    for row in sample[0].values():
        row["total_tokens"] = 2**55
    equal_cost = _one(_report(*sample))["allocation_latest"]
    assert equal_cost["same_counts"] == alloc["same_counts"] == equal_cost["within_tokens"]
    assert equal_cost["min_tokens"] == equal_cost["max_tokens"] == 5 * 2**55


def test_nonfinal_is_only_a_stopping_point_in_the_relaxed_comparison():
    report = _report(*_pool((("nonfinal", "none", "tools"), (True, True, False))))
    strict = _one(report)
    assert strict["seen"] == 2 and strict["selected"]["passed_final"] == 1
    relaxed = _one(report, "low_priority")
    assert relaxed["seen"] == 1 and relaxed["selected"]["passed_final"] == 0
    assert relaxed["selected"]["passed"] == 1
    assert relaxed["allocation_latest"]["same_counts"]["choices"] == 1


def test_no_lookahead_past_the_first_clear_answer():
    def pool():
        yield replay.Candidate("only", "none", 5000)
        raise AssertionError("consulted a later attempt")

    result = replay._choose(pool(), ("none",))
    assert result.selected == result.seen[0] and result.stopped


def test_all_three_unresolved_and_all_ties_keep_the_complete_denominator():
    inputs = _pool(*[(("tools",) * 3, (False,) * 3)] * 8)
    row = _one(_report(*inputs), cap=3)
    assert row["exhausted"] == 8 and row["seen"] == 24 and row["replaced"] == 0
    assert row["tokens"] == 2**24 - 1
    assert row["same_pool"] == {"choices": 6561, "sum_passed": 0, "better": 0, "equal": 6561, "worse": 0}


@pytest.mark.parametrize(
    "key,value",
    [
        ("group", "invalid"),
        ("group", "feedback"),
        ("group", "unverified"),
        ("group", "malformed"),
        ("group", "none"),
        ("priority", 1),
        ("total_tokens", -1),
        ("total_tokens", False),
        ("total_tokens", 2**63),
        ("passed", 0),
        ("extra", 1),
    ],
)
def test_unverified_groups_and_untyped_counts_are_not_accepted(sample, key, value):
    screens, labels = sample
    name = "FL01-r1.json"
    if key in labels[name]:
        labels[name][key] = value
    else:
        screens[name][key] = value
    with pytest.raises(ValueError):
        _report(screens, labels)


@pytest.mark.parametrize("changed", ["both", "screens", "labels", "mixed", "empty"])
def test_full_binding_to_all_three_repeats(sample, changed):
    screens, labels = sample
    if changed == "empty":
        screens.clear()
        labels.clear()
    if changed in ("both", "screens", "mixed"):
        screens.pop("FL01-r1.json")
    if changed in ("both", "labels", "mixed"):
        labels.pop("FL01-r2.json" if changed == "mixed" else "FL01-r1.json")
    with pytest.raises(ValueError):
        _report(screens, labels)


def test_aggregates_only_and_no_dependence_on_input_order(sample):
    screens, labels = sample
    report = _report(*sample)
    assert report == _report(dict(reversed(screens.items())), dict(reversed(labels.items())))
    text = json.dumps(report)
    assert not any(k in text for k in ("FL01", "FL02", "-r3.json", "tools", "syntax"))


def test_freeze_before_checked_labels_and_never_clobber_an_output(monkeypatch, tmp_path):
    screens, labels = _pool(*[(("tools", "none", "syntax"), (True, False, True))] * 8)
    files = [Path(name) for name in screens]
    events = []
    original = replay.freeze

    def freeze(data):
        result = original(data)
        events.append(len(result))
        return result

    def grade(data, digests, *, verify_snapshot):
        assert data is screens and digests == {"synthetic"} and verify_snapshot is True
        events.append("labels")
        return labels, {"verified": True}

    monkeypatch.setattr(replay.cost, "FILES", tuple(screens))
    monkeypatch.setattr(replay.cost, "sources", lambda _: files)
    monkeypatch.setattr(replay.audit, "_freeze", lambda _: (screens, {"synthetic"}))
    monkeypatch.setattr(replay, "freeze", freeze)
    monkeypatch.setattr(replay.audit, "checked_grades", grade)
    out = tmp_path / "new.json"
    replay.main(["--out", str(out)])
    assert events == [24, "labels"]
    assert json.loads(out.read_bytes())["verified"] is True
    out.write_bytes(b"kept")
    with pytest.raises(SystemExit):
        replay.main(["--out", str(out)])
    assert out.read_bytes() == b"kept"
    out = tmp_path / "rejected.json"
    screens[files[0].name]["group"] = "invalid"
    events.clear()
    with pytest.raises(SystemExit):
        replay.main(["--out", str(out)])
    assert events == [] and not out.exists()
