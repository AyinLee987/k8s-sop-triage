"""Optional query checks use synthetic traces and stay outside the reviewer packet."""

import json
from copy import deepcopy
from types import SimpleNamespace
from uuid import UUID

import pytest
from test_query_arguments import _FILTER, _LABEL
from test_query_arguments_history import _control, _history, _later
from test_query_comparison import KIND, MISSING
from test_query_visibility import PRIVATE
from test_tool_localization_query import _table
from test_trajectory_cost import SECRET
from test_trajectory_draft import load, save

from scripts import trajectory_review as review
from triage import query_arguments, tool_checklist

_TITLE = "## 查询参数复核"


def _private(text):
    for marker in (
        SECRET,
        PRIVATE,
        _FILTER,
        _LABEL,
        KIND,
        MISSING,
        "private-value",
        ".metadata.name",
        "boutique",
        "tool_call_id",
        "tool_call_metadata",
        "kubernetes_",
    ):
        assert marker not in text


def _inspect(raw):
    before = deepcopy(raw)
    old = tool_checklist.inspect(raw)
    assert "query_arguments" not in old and _TITLE not in tool_checklist.markdown(old)
    assert old == tool_checklist.inspect(raw, query_arguments=False)
    view = tool_checklist.inspect(raw, query_arguments=True)
    assert view == {**old, "query_arguments": query_arguments.inspect(raw)}
    rendered = tool_checklist.markdown(view)
    assert raw == before
    _private(json.dumps(view, ensure_ascii=False) + rendered)
    return view, rendered


@pytest.mark.parametrize("kind,field", [("table", "filter_pattern"), ("jq", "label_selector")])
def test_argument_only_survives_empty_primary_checklist(kind, field):
    view, note = _inspect(_history([kind]))
    assert view["state"] == "ready" and not view["rows"]
    assert view["first"] == view["first_visible"] == view["first_preview"] == view["reply_links"] == []
    (row,) = view["query_arguments"]["rows"]
    assert row["field"] == field and row["call"] == 1
    assert note.count(_TITLE) == 1
    section = note.split(_TITLE)[1]
    assert "#1" in section and field in section


def test_same_turn_and_later_comparisons_do_not_change_first_tool_error():
    raw = _history(
        ["table", _control("table")],
        [_table(), _control("table", expr=".spec.private-value", rows=1)],
        [_control("table")],
    )
    raw["tool_calls"].reverse()
    view, note = _inspect(raw)
    assert view["first"] == view["first_visible"] == [3]
    assert [r["code"] for r in view["rows"]] == ["columns"]
    assert not view["reply_links"]
    (row,) = view["query_arguments"]["rows"]
    assert row["call"] == 5 and row["earlier"] == [4]
    assert row["later"] == [_later(2, 2, "changed_projection", "nonempty"), _later(1, 3)]
    main, section = note.split(_TITLE)
    assert "#3" in main and "#5" not in main and "#3" not in section
    assert all(f"#{number}" in section for number in (5, 4, 2, 1))
    earlier, later = section.split("- #2 ", 1)
    changed, exact = later.split("- #1 ", 1)
    assert "#4" in earlier and "错误可见前" in earlier
    assert "表格列定义" in changed and "结果非空" in changed
    assert "完全一致" in exact and "结果为空" in exact


def test_unverified_history_is_distinct_from_no_supported_argument_error():
    raw = _history(["jq"])
    raw["conversation_history"] = deepcopy(raw["messages"])
    raw["conversation_history"][1]["content"] = "private-value"
    invalid, note = _inspect(raw)
    empty, _ = _inspect(_history([_control("jq")]))
    assert invalid["query_arguments"] == {"version": 1, "state": "abstain", "rows": []}
    assert empty["query_arguments"] == {"version": 1, "state": "ready", "rows": []}
    assert "label_selector" not in note and "#1" not in note


def test_cli_requires_tool_checks(tmp_path, capsys):
    src = save(tmp_path / "trace.json", _history(["table"]))
    out = tmp_path / "batch"
    with pytest.raises(SystemExit) as error:
        review.main([str(src), "--out", str(out), "--query-arguments"])
    assert error.value.code == 2 and not out.exists()
    assert "--tool-checks" in capsys.readouterr().err.splitlines()[-1]


def test_cli_indexes_argument_only_note_without_changing_baseline_or_packet(tmp_path, monkeypatch):
    raw = _history(["jq"], [_control("jq")])
    src = save(tmp_path / "trace.json", raw)
    fixed = UUID(int=123)
    monkeypatch.setattr(review, "uuid", SimpleNamespace(uuid4=lambda: fixed))
    old, new = tmp_path / "old", tmp_path / "new"
    args = [str(src), "--tool-checks", "--out"]
    assert review.main([*args, str(old)]) == 0
    assert review.main([*args, str(new), "--query-arguments"]) == 0
    assert load(src) == raw
    local = new / "local"
    folder = local / fixed.hex
    assert load(old / "local/summary.json")["tool_checks_notes"] == 0
    assert not (old / "local" / fixed.hex / "tool_checks.json").exists()
    assert load(local / "summary.json")["tool_checks_notes"] == 1
    note = load(folder / "tool_checks.json")
    assert note == tool_checklist.inspect(raw, query_arguments=True)
    index = (local / "tool_checks.md").read_text(encoding="utf8")
    assert index.count(f"[trace.json]({fixed.hex}/review.md)") == 1
    assert "### 查询参数复核" in index.splitlines() and _TITLE not in index.splitlines()
    rendered = (folder / "review.md").read_text(encoding="utf8")
    assert rendered.count(_TITLE) == 1
    assert tool_checklist.markdown(note) in rendered
    assert "label_selector" in rendered.split(_TITLE)[1]
    _private(index + json.dumps(note) + tool_checklist.markdown(note))
    for name in (
        "local/index.json",
        f"packets/{fixed.hex}.json",
        f"local/{fixed.hex}/baseline.json",
        f"local/{fixed.hex}/candidate.json",
    ):
        assert (old / name).read_bytes() == (new / name).read_bytes()


def test_cli_writes_each_state_but_counts_only_runs_with_either_kind_of_hit(tmp_path):
    src, out = tmp_path / "src", tmp_path / "batch"
    src.mkdir()
    inputs = {
        "FL01-r1.json": _history([_control("table")]),
        "FL01-r2.json": {**_history(["table"]), "prompt_version": "v3"},
        "FL01-r3.json": _history([_table()]),
        "FL01-r4.json": _history(["jq", _table()]),
    }
    for name, raw in inputs.items():
        save(src / name, raw)
    assert review.main([str(src), "--out", str(out), "--tool-checks", "--query-arguments"]) == 0
    local = out / "local"
    assert load(local / "summary.json")["tool_checks_notes"] == 2
    index = (local / "tool_checks.md").read_text(encoding="utf8")
    tickets = load(local / "index.json")
    assert {entry["source"] for entry in tickets.values()} == set(inputs)
    for ticket, entry in tickets.items():
        name = entry["source"]
        folder = local / ticket
        view = load(folder / "tool_checks.json")
        assert view == tool_checklist.inspect(inputs[name], query_arguments=True)
        rendered = (folder / "review.md").read_text(encoding="utf8")
        assert rendered.count(_TITLE) == 1
        assert tool_checklist.markdown(view) in rendered
        if name in ("FL01-r1.json", "FL01-r2.json"):
            assert name not in index and ticket not in index
            expected = "没有核实到" if name == "FL01-r1.json" else "无法核验"
            assert expected in rendered.split(_TITLE)[1]
        else:
            assert index.count(f"[{name}]({ticket}/review.md)") == 1
