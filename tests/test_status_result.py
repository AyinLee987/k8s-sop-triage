from scripts import status_result as r


def test_actual_reader_keeps_missing_separate_from_failures():
    audit = r.c.verified()["audit"]
    assert audit["types"] == [["Int64", "Int64", 30]]
    assert not any(audit["changed"].values())
    assert sum(w["unknown"] for w in audit["counts"]) == 198299
    before, after = audit["counts"]
    assert before["legacy"] == before["explicit"] == 84
    assert after["legacy"] == after["explicit"] == 26173
    assert after["retained"] == 25808
    assert after["no_child_err"] == 17471
    assert after["unknown_child_err"] == 7655


def test_whole_cohort_disagrees_with_any_gain_from_dropping_parent_errors():
    result = r.verified()
    assert not result["advance"]
    assert result["other"]["A"] == result["other"]["B"]
    assert result["other"]["B"]["hits"] == 0
    counts = result["counts"]
    assert all(not v["passed"] for v in counts.values())
    assert counts["main"]["both"] == {"n": 30, "E": 0, "F": 0}
    assert counts["has_child"]["answered"] == {"E": 16, "F": 6}
    assert counts["has_child"]["both"] == {"n": 6, "E": 0, "F": 0}
