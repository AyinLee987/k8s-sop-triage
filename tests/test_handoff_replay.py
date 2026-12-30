"""Validate the static drill-down against sealed data, without network access."""

import json

from scripts import handoff_replay as app


def test_public_page_preserves_every_outcome_and_no_raw_report():
    rows = app.frames()
    text = app.PAGE.read_text(encoding="utf8")
    assert app.render(rows) == text
    assert rows == json.loads(text.split("const rows=")[1].split(";")[0])
    assert len(rows) == 126 and len({tuple(r["job"]) for r in rows}) == 126
    assert sum(len(r["cards"]) for r in rows) == 44
    assert sum(r["whole"] == "gain" and bool(r["cards"]) for r in rows) == 5
    assert sum(bool(r["skip"]) for r in rows) == 16
    missed = []
    for r in rows:
        alerts = r["cards"]
        hits = sum(c[-1] == "loss" for c in alerts)
        if hits < sum(t[4] == "loss" for t in r["labels"]):
            missed.append(r["job"])
        for left, right, _, _ in alerts:
            name = r["old"][left[0] - 1][0]
            assert len(name) == 1 and all(r["now"][j - 1][0] == name for j in right)
    assert missed == [["311", "FL07-r1", "A", 2]]
    for s in (
        "sop-lab",
        "sop-copy",
        "fetch(",
        "<script src=",
        "https://",
        "http://",
        "tool_call_id",
    ):
        assert s not in text
    assert "default-src 'none'" in text
    assert app.render([{"text": "</script>"}]).count("</script>") == 1
