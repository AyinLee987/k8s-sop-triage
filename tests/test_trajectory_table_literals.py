"""The optional table note must not convert empty pages into confirmed tool errors."""

from types import SimpleNamespace
from uuid import UUID

import pytest
from test_query_comparison import SELECTOR
from test_table_literals import table
from test_tool_localization_query import _raw
from test_trajectory_draft import load, save

from scripts import trajectory_review
from triage import table_literals, tool_localization


@pytest.mark.parametrize("selector", [True, False])
def test_the_table_check_is_private_and_never_changes_the_localizer(tmp_path, monkeypatch, selector):
    optional = {"field": "null", "label": "null", "error": SELECTOR} if selector else {}
    raw = _raw([table(pattern="null", **optional)], [table("a private cell", "nullable", "NULL")])
    src = save(tmp_path / "trace.json", raw)
    ident = UUID("00000000-0000-4000-8000-000000000096")
    monkeypatch.setattr(trajectory_review, "uuid", SimpleNamespace(uuid4=lambda: ident))
    initial = tool_localization.locate(raw)
    old, new = tmp_path / "old", tmp_path / "new"
    before = trajectory_review.prepare(src, old)
    assert trajectory_review.main([str(src), "--tool-checks", "--out", str(new)]) == 0
    assert load(src) == raw
    after = load(new / "local/summary.json")
    assert after == dict(before, table_literals_notes=1, tool_checks_notes=int(selector))
    assert initial == tool_localization.locate(load(src))
    assert bool(initial["hits"]) is selector
    for file in (
        f"packets/{ident.hex}.json",
        f"local/{ident.hex}/candidate.json",
        f"local/{ident.hex}/baseline.json",
        "local/index.json",
    ):
        assert (new / file).read_bytes() == (old / file).read_bytes()
    assert not list(old.rglob("table_literals.*"))
    folder = new / "local" / ident.hex
    note = load(folder / "table_literals.json")
    [item] = note["rows"]
    assert item["category"] == ("selector" if selector else "empty")
    assert item["comparisons"][0]["matching_rows"] == 1
    assert (folder / "tool_checks.json").exists() is selector
    md = table_literals.markdown(note)
    assert md in (folder / "review.md").read_text(encoding="utf8")
    assert md in (new / "local/table_literals.md").read_text(encoding="utf8")
    assert "a private cell" not in md and "nullable" not in md


def test_no_inference_from_an_error_followed_by_a_different_projection(tmp_path):
    first = table(error=SELECTOR, field="null", pattern="null")
    later = table("private", expr=".metadata.labels")
    src = save(tmp_path / "incident.json", _raw([first], [later]))
    out = tmp_path / "review"
    trajectory_review.prepare(src, out, tool_checks=True)
    text = (out / "local/table_literals.md").read_text(encoding="utf8")
    assert "展示列也改变了" in text and "0 行含小写" not in text
    assert "private" not in text


def test_conflicting_history_cannot_publish_either_tool_note(tmp_path):
    raw = _raw([table(pattern="null")])
    raw["num_compactions"] = 1
    src = save(tmp_path / "incident.json", raw)
    out = tmp_path / "review"
    summary = trajectory_review.prepare(src, out, tool_checks=True)
    assert summary["tool_checks_notes"] == 0 and "table_literals_notes" not in summary
    assert not list(out.rglob("table_literals.*"))
