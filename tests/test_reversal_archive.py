from collections import Counter

import pytest

from scripts import reversal_archive as archive


def test_no_answer_keys_or_explanations_in_observed_choices():
    rows = archive.verified()
    assert Counter(v["version"] for v in rows.values()) == {
        329: 180,
        332: 360,
        337: 120,
        386: 24,
    }
    for k, row in rows.items():
        assert set(row) == {"version", "arm", "case", "first", "last"}
        for step in ("first", "last"):
            assert row[step] is None or row[step].keys() == {"service", "dispatch"}
        if row["version"] == 332:
            assert row["first"] == rows[row["case"] + "_329_extra"]["first"]
        if row["version"] == 337:
            assert (
                row["first"]
                == rows[row["case"] + "_337_" + row["arm"][0] + "P"]["first"]
            )


def test_missing_and_invalid_are_distinct():
    assert archive.choice(None) is None
    assert archive.choice({"service": None, "dispatch": "send"}) == {
        "service": None,
        "dispatch": "send",
    }
    with pytest.raises(ValueError):
        archive.choice({"service": "s", "dispatch": "?"})
