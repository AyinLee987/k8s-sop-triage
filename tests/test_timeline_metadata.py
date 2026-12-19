"""The optional metadata timeline freezes each visible prefix before linking to the archive."""

import json
from copy import deepcopy

import pytest
from test_decision_log_time import _time
from test_drift_metadata_followup import _DIRECT, _ENTRY, _first, query
from test_drift_metadata_rows import _ROW, _origin, _page
from test_drift_revision_notes import _other
from test_table_columns import _NAME, _table
from test_timeline_fields import _row
from test_tool_localization_query import _raw
from test_trajectory_cost import SECRET

from scripts import timeline_metadata as links
from scripts import trajectory_timeline as timeline
from scripts.trajectory_cost import FILES


def test_reverse_order_and_tied_attempts_survive_binding_without_the_values():
    raw = _raw([_origin(), _origin()], [_page([dict(_ROW, r=None)]), _page([_ROW])], [_page([_ROW])])
    raw["tool_calls"].reverse()
    h = raw["messages"]
    h[-5:-3] = reversed(h[-5:-3])
    saved = deepcopy(raw)
    groups = links.project(raw, _row(raw))
    assert raw == saved
    assert [(g["issued"], g["call"], g["columns"], g["visible_from"]) for g in groups] == [
        (1, 5, [3], 2),
        (2, 4, [3], 2),
    ]
    for g in groups:
        assert [
            (
                p["issued"],
                p["call"],
                p["visible_from"],
                p["first_attempt"],
                p["first_value"],
                p["values"]["nonblank"],
            )
            for p in g["peers"]
        ] == [(3, 3, 3, True, False, 0), (4, 2, 3, True, True, 1)]
    assert all(
        s not in json.dumps(groups)
        for s in (
            "private-",
            "7654321",
            "jq_expr",
            "scope",
            "metadata.",
            "2026-",
            "tool_call_id",
            "boutique",
            SECRET,
        )
    )


def test_new_page_cannot_change_a_past_frame_and_an_unrelated_table_is_not_a_jq_attempt():
    early = [[_origin()], [_table("services", _NAME)], [_other()]]
    raw = _raw(*early)
    [a] = links.project(raw, _row(raw))
    assert a["peers"][0]["projection"] == "not_projected"
    assert a["peers"][0]["visible_from"] == 4
    for replacement in (_page([_ROW]), _other()):
        raw = _raw(*early, [replacement])
        [g] = links.project(raw, _row(raw))
        assert {**g, "peers": [p for p in g["peers"] if p["visible_from"] <= 4]} == a
        if len(g["peers"]) > 1:
            p = g["peers"][1]
            assert p["visible_from"] == 5 and p["first_value"] and not p["first_attempt"]
    assert len(links._freeze(_raw(*early, [_page([_ROW])])["messages"])[1][0]["peers"]) == 2


def test_the_first_problem_must_be_the_earliest_across_tools():
    raw = _raw([_time()], [_origin()], [_page([_ROW])])
    assert links.project(raw, _row(raw)) == []
    raw = _raw([_first()], [query(_DIRECT, [_ENTRY])])
    [s] = links.project(raw, _row(raw))
    assert s["resource"] == "endpointslices" and s["columns"] == [2]
    assert s["peers"][0]["first_value"]


def test_changed_scope_does_not_establish_a_first_value():
    raw = _raw([_origin(label="app=private", pattern="private")], [_page([_ROW])])
    [s] = links.project(raw, _row(raw))
    [p] = s["peers"]
    assert s["original_filter"] and p["first_attempt"] and p["changed_selectors"] == ["label_selector"]
    assert "values" not in p and not p["first_value"]


@pytest.mark.parametrize("index", [0, 1])
@pytest.mark.parametrize("damage", ["archive", "id", "call", "response", "visible_from", "turn", "tool"])
def test_direct_links_cannot_borrow_a_mutated_archive_event(index, damage):
    raw = _raw([_origin()], [_other()])
    row = _row(raw)
    if damage == "archive":
        raw["tool_calls"][index]["result"]["data"] = "modified"
    elif damage == "id":
        raw["tool_calls"][index]["tool_call_id"] = "new"
    else:
        row["replay"]["events"][index][damage] = True
    with pytest.raises(ValueError):
        links.project(raw, row)


@pytest.mark.parametrize("damage", ["available", "turns", "compacted"])
def test_refuses_missing_boundaries(damage):
    raw = _raw([_origin()], [_other()])
    row = _row(raw)
    if damage == "available":
        row["replay"]["available"] = False
    elif damage == "turns":
        row["turns"] = 4
    else:
        raw["num_compactions"] = 1
    with pytest.raises(ValueError):
        links.project(raw, row)


@pytest.mark.parametrize(
    "options", [{}, {"include_queries": True, "include_progress": True, "include_dispatch": True}]
)
def test_opt_in_and_query_removal_are_independent(tmp_path, options):
    raw = _raw([_origin()], [_other()], [_page([_ROW])])
    src = tmp_path / FILES[0]
    src.write_text(json.dumps(raw), encoding="utf8")
    base = timeline.collect(src, **options)
    assert "metadataReview" not in timeline.render(base)
    extended = timeline.collect(src, include_metadata=True, **options)
    html = timeline.render(extended)
    assert "metadataReview.draw()" in html and "metadataPick" in html
    assert all(
        s not in html
        for s in (
            "innerHTML",
            "http://",
            "https://",
            "fetch(",
            "jq_expr",
            "tool_call_id",
            "private-a",
            "7654321",
            SECRET,
        )
    )
    [g] = extended["runs"][0].pop("metadata")
    assert g["peers"][-1]["first_value"]
    assert extended.pop("metadata") and extended == base


def test_single_incident_keeps_all_four_links_and_never_exposes_answer(tmp_path):
    raw = _raw([_origin(), _origin()], [_other(), _page([_ROW])])
    raw["tool_calls"].reverse()
    raw["conversation_history"] = raw.pop("messages")
    raw["analysis"] = raw.pop("result")
    src = tmp_path / "incident.json"
    src.write_text(json.dumps(raw), encoding="utf8")
    [r] = timeline.collect(src, include_metadata=True)["runs"]
    assert r["name"] == "incident" and len(r["metadata"]) == 2
    assert [(g["call"], page["call"]) for g in r["metadata"] for page in g["peers"]] == [
        (4, 2),
        (4, 1),
        (3, 2),
        (3, 1),
    ]
    out = tmp_path / "local.html"
    assert timeline.build(src, out, include_metadata=True) == {"runs": 1, "turns": 3, "calls": 4}
    assert "告警事件" in out.read_text(encoding="utf8")
    with pytest.raises(FileExistsError):
        timeline.build(src, out, include_metadata=True)
