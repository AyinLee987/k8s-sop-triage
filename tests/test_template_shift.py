from collections import Counter
from fractions import Fraction

import pytest

from scripts import template_shift as t


def test_field_preference_and_numeric_mask():
    assert t.normalize('{"message":"a  b12","msg":"ignore"}') == "a b<num>"
    assert t.normalize('{"message":null,"msg":"hi"}') == "hi"
    assert (
        t.normalize("abcdef123456 11111111-1111-1111-abcd-111111111111")
        == "<hex> <uuid>"
    )
    assert t.normalize("  malformed    54  ") == "malformed <num>"
    assert t.ten(list(range(10))) == list(range(10))
    assert t.ten(list(range(20))) == list(range(1, 20, 2))
    with pytest.raises(ValueError):
        t.ten([])


def test_total_variation_threshold_tie_and_precontrast():
    assert t.variation(Counter("abb"), Counter("aabb")) == Fraction(1, 6)
    assert t.variation(Counter("bb"), Counter("bbbb")) == 0
    assert t.variation(12, 15) == Fraction(1, 5)
    row = {"diff": {"drain": [[1, 10], [1, 10], [1, 10], [1, 2], [3, 10], [1, 1]]}}
    assert t.grade(row, "drain") == Fraction(1, 5)
    assert t.grade(row, "pre") == t.grade(row, "onset") == 0
    assert t.choose({"a": row}, "drain") == "a"
    assert t.choose({"a": row, "b": row}, "drain") is None
    assert t.choose({"a": row}, "pre") is None
    assert t.choose({"a": t.analyze([[]] * 8)}, "drain") is None


def test_archive_shape():
    data = t.verified()
    assert len(data["tables"]) == 30
    assert sum(len(table) for table in data["tables"].values()) == 480
    for table in data["tables"].values():
        for row in table.values():
            if "diff" in row:
                assert len(row["sample_unknown"]) == 7
                assert max(row["sample_unknown"]) <= 10
                assert row["clusters"] <= row["counts"][0]
