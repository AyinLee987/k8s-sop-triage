"""R292 lock all keyed candidates, disagreements and scope controls."""

import pytest

from scripts import exclusion_decisions as e


def test_old_sample():
    data = e.a.check()
    assert e.verify(data).keys() == {"FV07", "FL04"}
    assert len(e.leads(data["summary"]["details"])) == 9
    assert data["summary"]["groups"]["all"]["states"] == {
        "none": 98,
        "counter": 2,
        "paired": 4,
    }
    assert data["summary"]["readings"]["located"] == 3037
    assert data["summary"]["groups"]["codex"]["states"] == {"none": 50}
    assert data["usage"]["reconnects"] == 0
    assert all(not r["issue"] for r in data["readings"].values())


def test_screen_and_reader_can_match_the_object_in_separate_passages():
    result = e.check()
    assert all(r == {"matches": 2, "overlap": 1} for r in result["screens"].values())


def test_skipping_disputed_cases_or_disagreements_changes_the_roster():
    data = e.a.h.get(e.a.DOC)
    data["summary"]["details"]["FL04-r2"]["productcatalogservice"]["votes"] = [[], []]
    with pytest.raises(ValueError):
        e.verify(data)


def test_a_counter_cannot_disappear():
    data = e.a.h.get(e.a.DOC)
    data["readings"]["041"]["marks"][7][3] = None
    with pytest.raises(ValueError):
        e.verify(data)
