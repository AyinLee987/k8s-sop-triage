"""A text filter can select a different object after a column edit. Use only synthetic histories."""

import json
from copy import deepcopy
from types import SimpleNamespace
from uuid import UUID

import pytest
from test_table_columns import _CASES, _service, _table
from test_tool_localization_query import _raw
from test_trajectory_draft import load, save

from scripts import review_queue, tool_coach_replay, trajectory_review
from triage import tool_checklist

_PATTERN = "^private-match$|private-second +"
_SCOPE = {"label": "app=private-tag", "field": "metadata.name=private-object"}


def _failed(case, **params):
    kind, columns, error = case[:3]
    return _table(kind, columns, error=error, **params)


def _private(text):
    for value in (
        "private-",
        "SYNTH_1",
        "BIND_9",
        "PORT_27",
        "GROUP29",
        ".metadata.name",
        ".spec.ports",
        ".metadata.labels",
        "invalid array index",
        "tool_call_id",
        "filter_pattern",
    ):
        assert value not in text


@pytest.mark.parametrize("case", _CASES[:2], ids=["service", "slice"])
@pytest.mark.parametrize("later", ["absent", "dropped", "repaired"])
def test_filter_notice_at_first_diagnostic_is_independent_of_later_queries(case, later):
    options = {**_SCOPE, "pattern": _PATTERN}
    turns = [[_failed(case, **options)]]
    if later != "absent":
        columns = case[6] if later == "dropped" else case[5]
        turns.append([_table(case[0], columns, count=1, **options)])
    raw = _raw(*turns)
    before = deepcopy(raw)
    replay = tool_coach_replay.review(raw, query_arguments=True)
    (original,) = replay["rows"]
    assert original["action"] == ("manual" if case[3] == "service_label" else "preview")
    assert original["also_localized"] is True
    entry = review_queue.freeze(raw)
    assert entry["group"] == "tools" and entry["priority"] and entry["tools"] == "verified"
    assert ("column_checks" in entry) == (later == "dropped")
    (hint,) = entry["hints"]
    assert hint["code"] == "columns" and hint["confirmed"] is True
    assert hint["action"] == "verify" and hint["text_filter"] is True
    assert hint["advice"].startswith(original["advice"])
    assert "文本筛选" in hint["advice"] and "匹配的行" in hint["advice"]
    assert hint["visible_from"] == 2
    assert hint == review_queue.freeze(_raw(turns[0]))["hints"][0]
    assert raw == before and tool_coach_replay.review(raw, query_arguments=True) == replay
    _private(json.dumps(entry, ensure_ascii=False))


@pytest.mark.parametrize("case", _CASES[:2], ids=["service", "slice"])
@pytest.mark.parametrize("scope", [{}, {"pattern": ""}, {"label": _SCOPE["label"]}, {"field": _SCOPE["field"]}])
def test_selectors_preserve_supported_previews_without_reintroducing_label_edits(case, scope):
    raw = _raw([_failed(case, **scope)])
    (original,) = tool_coach_replay.review(raw, query_arguments=True)["rows"]
    (hint,) = review_queue.freeze(raw)["hints"]
    (row,) = tool_checklist.inspect(raw)["rows"]
    label = case[3] == "service_label"
    assert hint["action"] == row["action"] == ("manual" if label else "preview")
    assert ("kubernetes_jq_query" in hint["advice"]) == label
    assert hint["confirmed"] and hint["advice"] == original["advice"]
    assert "text_filter" not in hint and "text_filter" not in row
    assert row["edits"] == ([] if label else [case[3]])


@pytest.mark.parametrize("case", _CASES[2:], ids=["both-images", "second-image"])
def test_filtered_container_index_problem_remains_manual(case):
    raw = _raw([_failed(case, pattern=_PATTERN)])
    (hint,) = review_queue.freeze(raw)["hints"]
    (row,) = tool_checklist.inspect(raw)["rows"]
    assert hint["confirmed"] and hint["action"] == row["action"] == "manual"
    assert row["edits"] == [] and "text_filter" not in hint and "text_filter" not in row


def test_parallel_columns_bind_filter_to_issued_request_even_with_reversed_archive():
    raw = _raw([_service(pattern=_PATTERN), _service(), _failed(_CASES[1], pattern="")])
    raw["tool_calls"].reverse()
    entry = review_queue.freeze(raw)
    assert [(h["issued"], h["call"], h["action"]) for h in entry["hints"]] == [
        (1, 3, "verify"),
        (2, 2, "preview"),
        (3, 1, "manual"),
    ]
    assert [h["call"] for h in entry["hints"] if h.get("text_filter")] == [3]
    view = tool_checklist.inspect(raw)
    assert view["first_preview"] == [2]
    assert [r["call"] for r in view["rows"] if r.get("text_filter")] == [3]


def test_unconfirmed_filter_does_not_acquire_advice(monkeypatch):
    raw = _raw([_service(pattern=_PATTERN)])
    monkeypatch.setattr(review_queue.coach_feedback, "supports_hint", lambda *a, **kw: False)
    entry = review_queue.freeze(raw)
    (hint,) = entry["hints"]
    assert entry["group"] == "unverified" and not entry["priority"]
    assert not hint["confirmed"] and hint["advice"] is None and "text_filter" not in hint


@pytest.mark.parametrize("case", _CASES[:2], ids=["service", "slice"])
def test_combined_review_warns_in_both_local_notes_and_preserves_anonymous_material(
    tmp_path, monkeypatch, case
):
    src = save(tmp_path / "incident.json", _raw([_failed(case, pattern=_PATTERN, **_SCOPE)]))
    before = src.read_bytes()
    fixed = UUID("00000000-0000-4000-8000-000000000180")
    monkeypatch.setattr(trajectory_review, "uuid", SimpleNamespace(uuid4=lambda: fixed))
    baseline, both = tmp_path / "baseline", tmp_path / "both"
    old = trajectory_review.prepare(src, baseline)
    new = trajectory_review.prepare(src, both, tool_checks=True, review_queue=True)
    assert new == {**old, "tool_checks_notes": 1}
    assert src.read_bytes() == before
    for path in (
        "local/index.json",
        f"packets/{fixed.hex}.json",
        f"local/{fixed.hex}/baseline.json",
        f"local/{fixed.hex}/candidate.json",
    ):
        assert (baseline / path).read_bytes() == (both / path).read_bytes()
    local = both / "local"
    (entry,) = load(local / "queue.json")["rows"]
    assert entry["ticket"] == fixed.hex
    (hint,) = entry["hints"]
    checks = load(local / fixed.hex / "tool_checks.json")
    (row,) = checks["rows"]
    assert row["call"] == hint["call"] == 1 and hint["confirmed"] is True
    assert row["action"] == hint["action"] == "verify" and row["text_filter"] is hint["text_filter"] is True
    assert row["edits"] == checks["first_preview"] == []
    assert row["column_review"]["action"] == ("manual" if case[3] == "service_label" else "preview")
    _private(json.dumps([entry, checks], ensure_ascii=False))
    for path in ("queue.md", "tool_checks.md", f"{fixed.hex}/review.md"):
        text = (local / path).read_text(encoding="utf8")
        if path.endswith("/review.md"):
            text = text.split("## 工具错误与补查清单", 1)[1]
        assert "文本筛选" in text and "匹配的行" in text and "预览修正" not in text
        _private(text)
