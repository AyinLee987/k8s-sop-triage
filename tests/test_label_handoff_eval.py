import csv

import pytest

from scripts import label_handoff_eval as check


def mock_rows():
    items = []
    for _, meta in check.mapping():
        row = {key: "0" for key in check.FIELDS}
        row.update(meta)
        row.update(valid="1", hash="f" * 64)
        if row["copy"] == "1" or row["arm"] == "A":
            row["pod1"] = row["pod2"] = "1"
        items.append(row)
    return items


def test_both_repeats_have_to_pass_with_disagreements_against_recommendation():
    rows = mock_rows()
    assert check.decision(rows) == {
        "base_cases": 7,
        "extend_pair": True,
        "complete_transfer": True,
    }
    for r in rows:
        if r["rep"] == "2" and r["arm"] == "B" and r["copy"] == "0":
            r["pod2"] = "1"
    summary = check.tally(rows)
    assert summary["0", "2", "B"]["pod_lo"] == 0
    assert summary["0", "2", "B"]["pod_hi"] == 7
    assert not check.decision(rows)["extend_pair"]


def test_control_loss_or_invalid_slot_blocks_inference():
    rows = mock_rows()
    r = next(x for x in rows if x["arm"] == "B" and x["copy"] == "1")
    r["pod2"] = "0"
    assert not check.decision(rows)["extend_pair"]
    r["valid"] = "0"
    with pytest.raises(ValueError):
        check.tally(rows)
    r.update(pod1="0", hash=check.digest(None))
    assert check.tally(rows)["1", "both", "B"]["valid"] == 13
    assert not check.decision(rows)["extend_pair"]


def test_one_case_repeating_does_not_count_as_two_and_c_is_separate():
    rows = mock_rows()
    for r in rows:
        if (r["copy"] == "0" and r["case"] != rows[0]["case"]) or r["arm"] == "C":
            r["pod1"] = r["pod2"] = "0"
    assert check.decision(rows) == {
        "base_cases": 1,
        "extend_pair": False,
        "complete_transfer": False,
    }


def test_only_exact_rating_vectors():
    rows = mock_rows()
    with pytest.raises(ValueError):
        check.tally(rows[::-1])
    with pytest.raises(ValueError):
        check.tally(rows[:-1])
    rows[0]["namespace2"] = "2"
    with pytest.raises(ValueError):
        check.tally(rows)


def test_blind_ratings_need_the_full_order_and_notes(tmp_path):
    path = tmp_path / "private.csv"
    full = "".join(f"{i},0,1,0,1,0,checked\n" for i in range(1, 85))
    path.write_text(full)
    assert len(check.read(path)) == 84
    for text in (
        full[:-1] + "\n" + full,
        full.replace("checked", "", 1),
        full.replace("84,", "85,"),
        full.replace("0,", "3,", 1),
    ):
        path.write_text(text)
        with pytest.raises(ValueError):
            check.read(path)


def test_public_table():
    with check.DOC.open(encoding="utf8", newline="") as f:
        rows = list(csv.DictReader(f))
    tally = check.tally(rows)
    assert len(tally) == 18
    for (copy, rep, arm), stats in tally.items():
        assert stats["total"] == (14 if rep == "both" else 7)
        assert 0 <= stats["pod_lo"] <= stats["pod_hi"] <= stats["valid"]
