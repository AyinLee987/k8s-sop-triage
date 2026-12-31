from scripts import cue_timing_result as r


def test_compare_correct_population():
    d = r.verified()
    assert d["usage"]["total"] == 80
    groups = d["score"]["groups"]
    assert groups["right_conflict"] == ["q026", "q058", "q082"]
    assert groups["held"] == ["q001"]
    assert groups["first_wrong"] == ["q019", "q025", "q067"]
    assert len(groups["right"]) == 11
    assert len(d["score"]["cue"]["right"]) == 8
    assert len(d["score"]["cue"]["follow_false"]) == 3


def test_signed_times_and_display():
    text = r.render()
    assert r.t.DOC.with_suffix(".html").read_text(encoding="utf8") == text
    assert '"evidence":' not in text
    data, _ = r.payload()
    assert [data["pages"][k]["offset"] for k in ("q026", "q058", "q082")] == [6, 8, 3]
    assert all(v["visible"] for v in data["pages"].values())
