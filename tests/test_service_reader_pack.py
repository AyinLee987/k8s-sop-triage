"""Check the evidence boundary, counterbalancing and strict scoring before reading responses."""

import json
from collections import Counter, defaultdict

import pytest
import service_reader_pack as pack
import service_reader_score as score


def test_no_repeated_world_per_reader_or_decision_in_the_sheet():
    sheets, keys = pack.build()
    score._check(sheets, keys)
    per_case = defaultdict(dict)
    for book, sheet in sheets.items():
        assert all(
            key not in sheet
            for key in (
                "trigger",
                "basis",
                "checked",
                "state",
                "target_ready",
                "slice_port_difference",
                "through_turn",
            )
        )
        seen = set()
        for line in sheet.splitlines()[-36:]:
            row = json.loads(line)
            key = keys[book][row["id"]]
            assert key["case"] not in seen
            seen.add(key["case"])
            assert set(row) == {"id", "ref", "calls"}
            calls = row["calls"]
            (service,) = [c for c in calls if "svc" in c]
            assert len({c["n"] for c in calls}) == 3
            per_case[key["case"]][key["arm"]] = row["ref"], service
        assert seen == set(range(36))
        for group in range(12):
            spread = Counter(v["arm"] for v in keys[book].values() if v["case"] // 3 == group)
            assert spread == dict.fromkeys(pack._ARMS, 1)
    for arms in per_case.values():
        assert arms["original"] == arms["corrected"] == arms["summary"]


def test_scoring_distinguishes_support_from_correct_guess_and_action():
    _, keys = pack.build()
    upper = score.collect({book: {k: v["key"] for k, v in entries.items()} for book, entries in keys.items()})
    a, b, c = [upper["totals"][k] for k in pack._ARMS]
    assert all(x["exact"] == x["valid"] == x["cases"] == 36 for x in (a, b, c))
    assert [x["full_supported"] for x in (a, b, c)] == [12, 36, 33]
    assert [x["supported_decisions"] for x in (a, b, c)] == [6, 18, 18]
    assert a["conflicts"] == c["conflicts"] == 0 and b["conflicts"] == 3
    guess = score._grade({"full": "M", "key": ["U", []]}, ["M", [7, 9]])
    assert guess["unsupported_decisions"] == 1 and guess["full_supported"] == 0


@pytest.mark.parametrize("answer", [None, True, [], ["M", [True, 4]], ["M", [0]], ["other", []], ["M", "4"]])
def test_invalid_does_not_gain_points_or_shrink_the_denominator(answer):
    counts = score._grade({"full": "M", "key": ["M", [1, 4]]}, answer)
    assert counts["cases"] == 1 and counts["valid"] == counts["classification"] == counts["exact"] == 0


def test_strict_basis_and_digests_do_not_allow_post_hoc_edits():
    sheets, keys = pack.build()
    sheets["B"] += " "
    with pytest.raises(ValueError):
        score._check(sheets, keys)
    sheets, keys = pack.build()
    keys["C"]["C01"]["case"] = 55
    with pytest.raises(ValueError):
        score._check(sheets, keys)
    guess = score._grade({"full": "M", "key": ["M", [3, 5]]}, ["M", [3, 4]])
    assert guess["bad_citations"] == 1 and guess["full_supported"] == guess["supported_decisions"] == 0
    with pytest.raises(ValueError):
        score.collect({"A": {"B01": ["U", []]}, "B": {}, "C": {}})


def test_first_reader_submissions_against_the_unmodified_rubric():
    from pathlib import Path

    saved = Path(__file__).resolve().parent / "fixtures" / "service_reader_answers.json"
    result = score.collect(score.holmes_io.parse_object(saved.read_bytes().decode()))
    assert result["response_sha256"] == "c140880a12a27e8860193aa1624fb7afa692bd39303cd826db1bda9d70cf7e7f"
    outcomes = [result["totals"][arm] for arm in pack._ARMS]
    assert [x["full_supported"] for x in outcomes] == [12, 36, 33]
    assert [x["supported_decisions"] for x in outcomes] == [6, 18, 18]
    assert [x["uncertain"] for x in outcomes] == [30, 6, 9]
    assert [x["conflicts"] for x in outcomes] == [0, 3, 0]
    assert [x["page_bytes"] for x in outcomes] == [15630, 19512, 15126]
    for reader in result["by_book"].values():
        assert all(
            row["cases"] == row["exact"] == 12 and row["unsupported_decisions"] == 0 for row in reader.values()
        )
