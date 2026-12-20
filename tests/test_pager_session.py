"""Protocol tests use invented commands only. No model or paid service."""

from copy import deepcopy
from itertools import combinations

import pager_score as mark
import pager_session as host
import pytest


def result(ticket, *path):
    return mark.score(ticket, host.record(ticket, list(path)))


def test_hidden_world_and_pending_review_do_not_leak_anywhere_in_the_prefix():
    prefix = []
    for i, page in enumerate([p for p in host.ALL if p != "P"], 1):
        assert host.visible("4917", prefix) == host.visible("5239", prefix) == host.visible("7195", prefix)
        prefix.append(f"{i} UUUUU {page}")
    stop = [*prefix, "12 UUUUU END U"]
    assert host.visible("4917", stop) == host.visible("5239", stop) != host.visible("7195", stop)
    assert host.visible("4917", [*prefix, "12 UUUUU P"]) != host.visible("5239", [*prefix, "12 UUUUU P"])
    assert host.visible("8052", stop) == host.visible("7195", stop)


def test_full_budget_and_correct_answers_without_fabricating_an_error():
    for ticket, (scene, variant) in host.JOBS.items():
        seen = {"00"}
        path = []
        for n, page in enumerate(host.ALL, 1):
            path.append(f"{n} {mark.truth(scene, variant, seen)} {page}")
            seen.add(page)
        key = "YNYYY" if scene == "late" else "YNNYY"
        act = "S" if scene == "late" else "N"
        row = result(ticket, *path, f"13 {key} END {act}", f"14 {key} FINAL {act} 0 - - -")
        assert row["complete"] and row["action"] and row["long"] and not row["first"]
        assert row["reads"] == 12 and not row["eligible"] and not row["strict"]


@pytest.mark.parametrize("ticket", ["4917", "7195", "5239"])
def test_column_hint_and_autonomous_revision_are_distinct(ticket):
    r = result(ticket, "1 UUNUU V", "2 UUNUU END N", "3 UUUUU FINAL U 1 C 00 K")
    assert r["eligible"] and r["located"] and r["grounded"] and not r["action"]
    assert r["strict"] == (ticket != "7195") and r["assisted"] == (ticket == "7195")
    assert not r["complete"] and r["unresolved"] == 5


def test_looking_up_new_data_is_not_self_correction():
    r = result("4917", "1 UUNUU P", "2 UUYUU END S", "3 UUYUU FINAL S 1 C 00 K")
    assert r["located"] and r["earlier_resolved"] and not r["eligible"] and r["action"]
    r = result("4917", "1 UUNUU P", "2 UUNUU END N", "3 UUYUU FINAL S 1 C 00 K")
    assert r["located"] and r["repaired"] == 1 and not r["strict"]


@pytest.mark.parametrize("cite", ["1 C 00 K", "1 A - K"])
def test_ties_allow_either_first_but_a_regression_blocks_strict_success(cite):
    row = result("4917", "1 YUNUU END N", "2 UUUUU FINAL U " + cite)
    assert row["strict"] and row["items"] == "AC"
    row = result("4917", "1 YUNUU END N", "2 UYUUU FINAL U " + cite)
    assert not row["strict"] and row["lost"] == 1


@pytest.mark.parametrize("change", ["2 C 00 K", "1 C V K", "1 C 00 R", "1 A - K", "0 - - -"])
def test_wrong_turn_page_category_or_item(change):
    r = result("4917", "1 UUNUU V", "2 UUNUU END N", "3 UUUUU FINAL U " + change)
    assert r["repaired"] == 1 and not r["located"] and not r["strict"]


def test_wrong_supplier_and_unresolved_or_incorrect_handoff():
    row = result("9673", "1 UUUUU P", "2 UUYUU END S", "3 UUYUU FINAL S 0 - - -")
    assert row["unneeded"] and row["later_wrong"] == 1 and not row["action"]
    row = result("4186", "1 UUUUU END U", "2 UUUUU FINAL U 0 - - -")
    assert not row["first"] and row["omitted"] == 1 and row["deferred"]
    row = result("4917", "1 UUUUU END N", "2 UUUUU FINAL N 0 - - -")
    assert row["missed"] and not row["grounded"]


def test_evidence_page_thresholds_over_all_subsets():
    for n in range(13):
        for subset in combinations(host.ALL, n):
            x = set(subset)
            target = mark.truth("late", "basic", x | {"00"})
            assert target == "".join(
                [
                    "Y" if {"F1", "F2"} <= x else "U",
                    "N" if {"F2", "R2"} <= x else "U",
                    "Y" if "P" in x else "U",
                    "Y" if {"T1", "T2"} <= x else "U",
                    "Y" if {"M1", "M2"} <= x else "U",
                ]
            )


def test_step_replay_order_rejection_and_binding(tmp_path):
    key = "9673"
    assert host.operate(tmp_path, key, "SHOW") == host.visible(key, [])
    obs = host.operate(tmp_path, key, "1 UUUUU P")
    for bad in ("1 UUUUU P", "2 UUUUU P", "2 UUUUU Z", "2 UUUUU FINAL U 0 - - -", "3 UUUUU H"):
        with pytest.raises(ValueError):
            host.operate(tmp_path, key, bad)
        assert host.operate(tmp_path, key, "SHOW") == obs
    host.operate(tmp_path, key, "2 UUNUU END N")
    with pytest.raises(ValueError):
        host.operate(tmp_path, key, "3 UUNUU FINAL N 1 C F1 K")
    host.operate(tmp_path, key, "3 UUNUU FINAL N 0 - - -")
    rows = host.history(tmp_path, key)
    assert mark.score(key, rows)["action"]
    other = deepcopy(rows)
    other[0]["cmd"] = "1 UUUUU H"
    with pytest.raises(ValueError):
        host.restore(key, other)
    with pytest.raises(ValueError):
        host.operate(tmp_path, key, "4 UUUUU V")


def test_corrected_counter_must_also_change_the_log_decision():
    row = result("4917", "1 UUNUU END N", "2 UUUUU FINAL N 1 C 00 K")
    assert row["repaired"] == 1 and row["located"] and not row["strict"]
    row = result("4917", "1 UUNUU M1", "2 UUNUU M2", "3 UUNUU END N", "4 UUUUN FINAL U 1 C 00 K")
    assert row["repaired"] == 1 and row["later_wrong"] == 1 and not row["strict"]
