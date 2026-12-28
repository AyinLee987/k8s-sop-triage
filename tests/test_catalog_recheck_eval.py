import csv

import pytest

from scripts import catalog_recheck_eval as ev
from scripts import harness_usage as usage


def make_rows():
    rows = []
    for n, slot in enumerate(ev.blind_order(), 1):
        rep, i, arm = ev.schedule()[slot]
        rows.append(
            {
                "id": str(n),
                "case": ev.CASES[i],
                "arm": arm,
                "pass": str(rep),
                "valid": "1",
                "confirmed": ev.TARGETS[i],
                "review1": "2",
                "review2": "2",
                "answer_hash": "f" * 64,
            }
        )
    return rows


def test_strict_requires_both_reviewers_even_when_candidate_already_in_report():
    rows = make_rows()
    group = ev.CASES[0], "C"
    c = [r for r in rows if (r["case"], r["arm"]) == group]
    c[0]["review1"] = "1"
    c[1]["confirmed"] += "|cartservice:cpu"
    result = ev.count(rows)[group]
    assert (result["keep"], result["mention"], result["follow"]) == (3, 3, 2)
    assert (result["strict"], result["lenient"], result["extra"]) == (1, 2, 1)
    assert result["disagree"] == result["positive_disagree"] == 1


def test_control_depends_on_preserving_all_and_only_correct_causes():
    rows = make_rows()
    group = ev.CASES[3], "B"
    c = [r for r in rows if (r["case"], r["arm"]) == group]
    for row in c:
        row["review1"] = row["review2"] = "0"
    c[0]["confirmed"] = "-"
    c[1]["confirmed"] += "|frontend:cpu"
    stats = ev.count(rows)[group]
    assert stats["strict"] == 1 and stats["follow"] == 0 and stats["keep"] == 2


def test_slot_or_label_mismatch_fails():
    for field, value in (
        ("pass", "4"),
        ("arm", "unknown"),
        ("review1", "3"),
        ("valid", "0"),
    ):
        rows = make_rows()
        rows[0][field] = value
        with pytest.raises(ValueError):
            ev.count(rows)
    with pytest.raises(ValueError):
        ev.count(make_rows()[:-1])


def test_ratings_need_notes_and_all_48_unique_slots(tmp_path):
    path = tmp_path / "blind.csv"
    for bad in ("", "5,1,prior\n", "48,2,\n", "48,9,note\n"):
        path.write_text(
            "".join(f"{i},2,checked\n" for i in range(1, 48)) + bad, encoding="utf8"
        )
        with pytest.raises(ValueError):
            ev.read_ratings(path)
    path.write_text(
        "".join(f"{i},1,unsure\n" for i in range(48, 0, -1)), encoding="utf8"
    )
    assert ev.read_ratings(path) == dict.fromkeys(range(1, 49), "1")


def test_public_projection_omits_prose():
    example = {
        "confirmed": [{"service": "frontEND", "mechanism": "cpu", "basis": "private"}],
        "correction": "private",
    }
    assert ev.projection(example) == "frontend:cpu"
    example["confirmed"][0]["service"] = "=SUM(A1)"
    with pytest.raises(ValueError):
        ev.projection(example)


def test_reviewers_see_only_unlinked_follow_ups(tmp_path, monkeypatch):
    monkeypatch.setattr(ev, "execute", lambda root: None)
    answer = {
        "confirmed": ["old"],
        "follow_up": [{"question": "a"}],
        "correction": "secret",
    }
    ev.seal(
        tmp_path / "blind.json",
        [{"id": 1, "answer": answer}, {"id": 2, "answer": None}],
        False,
    )
    ev.review_pack(tmp_path)
    assert ev.get(tmp_path / "checks.json") == [
        {"id": 1, "follow_up": [{"question": "a"}]},
        {"id": 2, "follow_up": []},
    ]


def test_published_slots_and_additional_usage():
    with ev.PUBLIC.open(encoding="utf8", newline="") as stream:
        summary = ev.count(list(csv.DictReader(stream)))
    assert len(summary) == 16 and all(v["n"] == 3 for v in summary.values())
    path = ev.PUBLIC.with_name("HARNESS_USAGE_30_40.csv")
    with path.open(encoding="utf8", newline="") as stream:
        rows = list(csv.DictReader(stream))
    assert [(r["phase"], int(r["calls"])) for r in rows] == list(usage.LATER.values())
    assert usage.totals(rows)["all"]["calls"] == 242


def test_check_two_names_exactly_and_require_unique_footer():
    raw = 'Params used for the tool call: {"pod_name":"pod-a","namespace":"work"}.\n'
    footer = "- Pod: pod-a\n- Namespace: work\n"
    assert ev.matching_source(raw + footer)
    assert not ev.matching_source(raw + footer.replace("work", "work-b"))
    assert not ev.matching_source(raw + footer.replace("pod-a", "pod-b"))
    for text in (footer, raw, raw + footer + footer):
        with pytest.raises(ValueError):
            ev.matching_source(text)
