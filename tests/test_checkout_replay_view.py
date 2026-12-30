import json

import pytest

from scripts import checkout_replay_view as v


def test_escape_and_safeguards():
    with pytest.raises(ValueError):
        v.render([])
    page = v.render([{"example": "</script>"}])
    assert page.count("</script>") == 1 and v.DELIMITER not in page
    assert "<script src=" not in page and "default-src" in page
    assert json.loads(page.split("const rows=")[1].split(";")[0]) == [
        {"example": "</script>"}
    ]


def test_published_replay_matches_all_projections():
    rows = v.frames(v.result.check())
    assert len(rows) == 72
    assert (v.result.DOC.parent / "CHECKOUT_REPLAY.html").read_text(
        encoding="utf8"
    ) == v.render(rows)
    assert rows[27]["paths"]["M"]["answer"] == "---"
    assert rows[27]["paths"]["M"]["can"] == "-+-"
    assert rows[44]["status"] == "draft_missing"
    assert rows[44]["plan"] is None
    assert all(set(r["paths"]) == set(v.trial.CHOICES) for r in rows)
    assert all("arm" not in r and "truth" not in r for r in rows)
