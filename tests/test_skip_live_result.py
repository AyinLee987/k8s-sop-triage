from copy import deepcopy

import pytest

from scripts import skip_live_result as r


def test_frozen_originals_and_both_windows():
    lock = r.source.verified()
    for case, svc, n, slow in (
        ("FV03", "checkoutservice", 18, 17),
        ("FV07", "emailservice", 35, 35),
    ):
        item = lock["cases"][case]
        assert item["choices"] == {"slow": [svc], "failed": []}
        assert item["before"] == {"slow": [], "failed": []}
        for view, count, flagged in (("baseline", n, 0), ("probe", slow, slow)):
            (row,) = [z for z in item[view]["rows"] if z["service"] == svc]
            assert (row["success"], row["slow"], row["failed"]) == (count, flagged, 0)
        assert item["connections"]["healthy"][svc]["fast"] == 12
        current = item["connections"]["incident"][svc]
        assert (current["slow"], current["unknown"]) == (11, 1)
        assert item["decision"]["send"]["U"]
        assert item["decision"]["send"]["C"] == (case == "FV07")


def test_score_and_stop_even_if_all_final_reports_pass():
    stat = r.verified()
    assert stat["checks"] == {
        "complete": True,
        "accepted_each": True,
        "both_skipped": False,
        "no_loss": True,
    }
    assert not stat["advance"] and stat["cost"]["total"]["calls"] == 18
    v = stat["cases"]["FV07"]
    assert v["original"]["extra"] == [1, 1]
    assert v["original"]["causes"][1]["position"] == "no"
    assert all(q["grade"]["strict"] == "yes" for q in v["reviews"])
    groups = stat["groups"]
    assert groups["keep"]["stable"] == ["FV03"]
    for a in ("all", "T", "U", "C"):
        assert groups[a]["stable"] == ["FV03", "FV07"]
        assert groups[a]["vs_original"]["gain"] == [["FV07", 1], ["FV07", 2]]
        assert groups[a]["total"]["strict"] == 4
        assert groups[a]["total"]["cost"]["calls"] == (2 if a == "C" else 4)


def test_reject_out_of_band_rewrite_or_grade_edit():
    lock = r.source.verified()
    data = r.h.get(r.DOC)["data"]
    wrong = deepcopy(data)
    wrong["labels"][0]["roots"] = None
    with pytest.raises(ValueError):
        r.calculate(lock, wrong)
    broken = deepcopy(data)
    marks = broken["grades"][next(iter(broken["grades"]))]["marks"]
    marks["strict"] = not marks["strict"]
    with pytest.raises(ValueError):
        r.calculate(lock, broken)
    mutated = deepcopy(lock)
    mutated["cases"]["FV07"]["original"] = []
    with pytest.raises(ValueError):
        r.calculate(mutated, data)
