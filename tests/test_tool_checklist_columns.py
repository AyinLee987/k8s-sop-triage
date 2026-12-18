"""Column advice is private, optional, and independent of the original follow-up audit."""

import json
from copy import deepcopy

import pytest
from test_endpoint_query import ADDRESS, BAD_IP, IP, OK, query
from test_query_visibility import PRIVATE
from test_table_columns import _CASES, _REDUCED, _REPAIRED, _service, _table
from test_tool_localization_query import _raw
from test_tool_localization_query import _table as generic
from test_trajectory_cost import SECRET

from triage import table_columns, tool_checklist, tool_followup


def _review(raw):
    original = deepcopy(raw)
    view = tool_checklist.inspect(raw)
    frozen = deepcopy(view)
    note = tool_checklist.markdown(view)
    assert view == frozen and raw == original
    assert view["state"] == "ready" and note.strip()
    plans = {p.summary["call"]: p.summary for p in table_columns.proposals(raw)}
    for row, audited in zip(view["rows"], tool_followup.audit(raw)["rows"], strict=True):
        assert {k: row[k] for k in audited} == audited
        if row["call"] in plans:
            assert row["column_review"] == plans[row["call"]]
            assert row["status"] == "unsupported" and row["followups"] == []
        else:
            assert "column_review" not in row
    text = json.dumps(view, ensure_ascii=False, allow_nan=False) + note
    for token in (
        PRIVATE,
        SECRET,
        "private-value",
        "private-selector",
        "SYNTH_1",
        "PORT_27",
        "GROUP29",
        "BIND_9",
        "IMG_B",
        "tool_call_id",
        "invalid array index",
        "array index out of bounds",
        ".metadata.name",
        ".spec.ports",
        ".spec.template.spec",
        ".metadata.labels",
    ):
        assert token not in text
    return view, note


@pytest.mark.parametrize("case", _CASES[:2], ids=["service", "label"])
@pytest.mark.parametrize("later", ["absent", "dropped", "repaired", "both"])
@pytest.mark.parametrize("pattern", [None, "", "private-value"])
def test_verify_a_filtered_or_observed_projection_without_losing_its_original_record(case, later, pattern):
    kind, columns, error, issue, positions, repaired, reduced = case
    scope = {"label": "app=private-selector", "pattern": pattern}
    turns = [[_table(kind, columns, error=error, **scope)]]
    if later in ("dropped", "both"):
        turns.append([_table(kind, reduced, count=2, **scope)])
    if later in ("repaired", "both"):
        turns.append([_table(kind, repaired, count=1, **scope)])
    view, note = _review(_raw(*turns))
    (row,) = view["rows"]
    check = row["column_review"]
    label = issue == "service_label"
    assert check["columns"] == positions and check["issue"] == issue
    assert check["action"] == ("manual" if label else "preview")
    assert row["edits"] == ([] if pattern or label else [issue]) and view["reply_links"] == []
    assert ("kubernetes_jq_query" in note) == label
    assert row.get("text_filter", False) is bool(pattern)
    assert ("文本筛选" in note) == bool(pattern)
    verify = bool(pattern) or later in ("repaired", "both")
    assert row["action"] == ("verify" if verify else ("manual" if label else "preview"))
    assert view["first_preview"] == ([] if verify or label else [1])
    assert len(check["later"]) == len(turns) - 1
    assert all(f"#{n}" in note for n in range(1, len(turns) + 1))


@pytest.mark.parametrize("case", _CASES[2:], ids=["both-images", "second-image-only"])
def test_dropping_an_out_of_bounds_container_never_licenses_a_different_image(case):
    kind, columns, error, _, positions, _, reduced = case
    view, note = _review(_raw([_table(kind, columns, error=error)], [_table(kind, reduced, count=1)]))
    (row,) = view["rows"]
    assert row["column_review"]["columns"] == positions
    assert row["action"] == "manual" and row["edits"] == []
    assert view["first_preview"] == view["reply_links"] == []
    assert "#2" in note


def test_a_generic_column_failure_has_no_specialized_plan():
    view, _ = _review(_raw([generic()]))
    (row,) = view["rows"]
    assert row["code"] == "columns" and "column_review" not in row
    assert row["action"] == "manual" and row["edits"] == view["first_preview"] == []


def test_first_preview_skips_manual_calls_and_retains_same_turn_ties_in_archive_order():
    kind, columns, error, *_ = _CASES[1]
    raw = _raw(
        [generic()],
        [_service(), _table(kind, columns, error=error), _service(label="app=other")],
        [_service()],
    )
    raw["tool_calls"].reverse()
    view, _ = _review(raw)
    assert view["first"] == view["first_visible"] == [5]
    assert view["first_preview"] == [2, 4]
    label = next(r for r in view["rows"] if r["call"] == 3)
    assert label["action"] == "manual" and label["edits"] == []


def test_a_repair_issued_before_the_error_was_visible_cannot_override_a_dropped_projection():
    raw = _raw(
        [_service()], [_table("services", _REPAIRED, count=1)], [_table("services", _REDUCED, count=1)]
    )
    raw["messages"][3], raw["messages"][4] = raw["messages"][4], raw["messages"][3]
    view, _ = _review(raw)
    (row,) = view["rows"]
    assert row["action"] == "preview" and view["first_preview"] == [1]
    assert [(item["call"], item["relation"]) for item in row["column_review"]["later"]] == [(3, "dropped")]


def test_column_comparisons_never_join_the_separate_endpoint_reply_index():
    raw = _raw(
        [_service(), query(IP, err=BAD_IP)], [_table("services", _REPAIRED, count=1), query(ADDRESS, OK)]
    )
    view, _ = _review(raw)
    assert view["first_preview"] == []
    assert view["reply_links"] == [{"call": 4, "turn": 2, "visible_from": 3, "for_calls": [2]}]
    assert [r["action"] for r in view["rows"]] == ["verify", "verify"]
