"""R421. Legacy registration gaps are distinct from invalid review calls."""

from scripts import outer_review_result as r


def test_unpaired_history_matches_pre_score_revision():
    keys = sorted(r.h.get(r.t.DOC)["panels"])
    first, second, labels, top, chosen = r.history(keys)
    assert all(first.values()) and [k for k in second if not second[k]] == ["t051"]
    assert set(chosen) == {k for k in keys if labels[k]["fault"] == "delay"}
    assert all(top[k] == labels[k]["service"] for k in keys)
    assert len(keys) == 13 and len(chosen) == 8
    assert all(labels[k]["fault"] == "loss" for k in keys if k not in chosen)


def test_perfect_reviewer_has_no_inferred_error_on_incomplete_case():
    panels = r.h.get(r.t.DOC)["panels"]
    inputs = {
        k: {a: {"service": p["记录方"], "dispatch": "hold"} for a in r.t.ARMS}
        for k, p in panels.items()
    }
    result = r.report(inputs, {"valid": 39})["score"]
    assert len(result["all"]["one"]["A"]["service"]) == 13
    assert len(result["all"]["one"]["A"]["exact"]) == 12
    assert len(result["eligible"]["one"]["A"]["exact"]) == 7
    assert not result["advance"]
