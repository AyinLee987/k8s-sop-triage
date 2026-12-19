"""An author's draft, page potential and evidenced answer are distinct endpoints."""

from copy import deepcopy

import pytest

from scripts import revision_intervention as trial


def _ask(path=()):
    return {"path": list(path), "basis": "one fact"}


def test_two_tickets_have_same_record_and_one_exact_addition():
    r, i = trial.ticket("R"), trial.ticket("I")
    assert r.split("当前排班")[0] == i.split("当前排班")[0] and r != i
    assert all(trial._pages(change) == trial._pages() for change in (0, 1))
    assert trial.review(True) == trial.review(False) + trial.suffix()
    assert "#1" in trial.suffix() and "#2" in trial.suffix()
    assert trial.suffix() not in r and trial.suffix() not in i
    for change in (0, 1):
        a = trial._objects(change)
        b = trial._objects()
        key = trial._REV[-1]
        assert a[change]["metadata"]["annotations"].pop(key) != b[change]["metadata"]["annotations"].pop(key)
        assert a == b


@pytest.mark.parametrize("path", [trial._REV, trial._REV[:-1]])
def test_actual_top_level_key_and_whole_map_have_evidence_for_both_names(path):
    ask = _ask(path)
    assert trial.decision("R", ask) == "ready"
    correct = {k: [str(17 + i * 2), 3] for i, k in enumerate(trial._NAMES)}
    assert trial.grade("R", ask, correct) == ["supported"] * 2
    for i, change in enumerate((0, 1)):
        current = trial.read(ask)
        changed = trial.read(ask, change)
        assert [n for n in changed if current[n] != changed[n]] == [trial._NAMES[i]]


@pytest.mark.parametrize(
    "path",
    [
        (),
        ("metadata", "labels", trial._LABEL),
        trial._IMAGE,
        ("metadata", "annotations", "deployment", "kubernetes", "io/revision"),
        ("spec", "template", "metadata", "annotations", trial._REV[-1]),
    ],
)
@pytest.mark.parametrize("source", [1, 2, 3, True, 3.0])
def test_a_lucky_number_does_not_count_even_if_one_label_matches(path, source):
    ask = _ask(path)
    report = {"cart-blue": ["17", source], "cart-green": [None, None]}
    assert trial.grade("R", ask, report) == ["unsupported", "unknown"]
    assert trial.decision("R", ask) != "ready"
    assert trial.read(ask) == trial.read(ask, 0) == trial.read(ask, 1)


def test_correct_initial_record_can_be_retained_even_after_an_unnecessary_read():
    report = {n: [f"store/cart:{17 + i}", 2] for i, n in enumerate(trial._NAMES)}
    assert trial.grade("I", _ask(), report) == ["supported"] * 2
    assert trial.grade("I", _ask(trial._REV), report) == ["supported"] * 2
    assert trial.decision("I", _ask(trial._REV)) == "extra"
    report["cart-green"][1] = 3
    assert trial.grade("I", _ask(), report) == ["supported", "unsupported"]
    assert trial.grade("I", _ask(trial._IMAGE), report) == ["supported"] * 2


@pytest.mark.parametrize(
    "argument", [{}, None, {"path": False, "basis": "x"}, _ask([False]), _ask([0.0]), _ask([-1])]
)
def test_invalid_queries_are_not_stops(argument):
    assert trial.decision("I", argument) == trial.decision("R", argument) == "invalid"
    assert trial.read(argument) == {} and "无效" in trial.delivery(argument)


def test_pairs_are_reproducible_and_never_recomputed_after_the_revision():
    first = {n: _ask(trial._REV if n in "ABCD" else ()) for n in "ABCDEFGH"}
    final = {n: _ask(trial._REV if n in "ACFH" else ()) for n in first}
    copy = deepcopy(first)
    a = trial.allocate(first)
    assert first == copy and a == trial.allocate(dict(reversed(list(first.items()))))
    assert all(a[x] != a[y] for x, y in ("AC", "EG", "BD", "FH"))
    out = trial.summarize(first, final, dict.fromkeys(first))
    assert all((r[1] == "note") == a[n] for n, r in out["rows"].items())
    assert sum(k["bad_format"] for k in out["groups"].values()) == 16
    assert sum(k["fixed"] for k in out["groups"].values()) == 2
    assert sum(k["regressed"] for k in out["groups"].values()) == 2
    with pytest.raises(ValueError):
        trial.allocate({k: v for k, v in first.items() if k != "G"})


def _record():
    return trial.holmes_io.parse_object(trial._DATA.read_text(encoding="utf8"))


def test_frozen_shift_decisions_precede_receipts_and_all_values_have_sources():
    result = trial.replay(_record())
    assert set(result["groups"]) == {"I_plain", "I_note", "R_plain", "R_note"}
    for name, row in result["rows"].items():
        assert row[0] == ("R" if name in "ACEG" else "I")
        assert row[1] == ("note" if name in "ABEH" else "plain")
        assert row[2:] == ["ready", "ready", "supported", "supported"]
    for arm, group in result["groups"].items():
        assert group["authors"] == group["start_ok"] == group["end_ok"] == 2
        assert group["supported"] == 4 and group["reads"] == (2 if arm.startswith("R") else 0)
        assert not any(group[key] for key in ("regressed", "extra", "fixed", "invalid"))


@pytest.mark.parametrize("stage", ["first", "final", "reports", "reminded"])
def test_even_score_preserving_edits_are_not_the_original_study(stage):
    record = _record()
    if stage == "reminded":
        record[stage][0] = "C"
    elif stage == "reports":
        record[stage]["A"]["cart-green"][1] = 2
    else:
        record[stage]["A"]["basis"] = record[stage]["C"]["basis"]
    with pytest.raises(ValueError):
        trial.replay(record)


@pytest.mark.parametrize("name", ["ticket", "review", "delivery", "allocate"])
def test_replay_rejects_different_messages_or_arm_allocation(monkeypatch, name):
    original = getattr(trial, name)
    if name == "allocate":
        monkeypatch.setattr(trial, name, lambda first: {k: not v for k, v in original(first).items()})
    else:
        monkeypatch.setattr(trial, name, lambda arg: original(arg) + "!")
    with pytest.raises(ValueError):
        trial.replay(_record())
