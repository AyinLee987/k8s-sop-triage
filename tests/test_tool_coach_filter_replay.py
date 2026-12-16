"""An empty filtered table may justify a local warning. No selector is ever run or cleared."""

import json
from copy import deepcopy

import pytest
from test_table_columns import _service
from test_table_literals import table
from test_tool_localization_query import _raw

from scripts import tool_coach_replay as replay


def _check(raw):
    before = deepcopy(raw)
    report = replay.review(raw, table_filters=True)
    view = report.pop("table_filters")
    assert report == replay.review(raw, query_arguments=True)
    assert before == raw
    assert "private" not in json.dumps(view)
    return view


@pytest.mark.parametrize(
    "cohort,relation,gain",
    [
        (["filter"], "new", 0),
        (["error"], "none", 0),
        (["both"], "same", 0),
        (["filter", "control", "error"], "earlier", 2),
        (["error", "filter"], "later", 0),
    ],
)
def test_compare_to_existing_first_decision_without_relabeling_controls(cohort, relation, gain):
    batches = {
        "error": [_service()],
        "filter": [table(pattern="null")],
        "both": [table(pattern="null"), _service()],
        "control": [table("private-row")],
    }
    raw = _raw(*(batches[item] for item in cohort))
    raw["tool_calls"].reverse()
    view = _check(raw)
    assert view["first_vs_v2"] == relation and view["lead_turns"] == gain
    assert view["new_decisions"] == int(relation not in ("none", "same"))
    assert view["reference"] == "ready" and view["reference_only"] == []
    assert all(r["also_localized"] is True for r in view["rows"])


def test_later_archive_change_cannot_silence_a_warning_on_arrival():
    raw = _raw([table(pattern="null", label="null")])
    (item,) = _check(raw)["rows"]
    assert item["also_localized"] and item["literal_label"] and item["at_final"]
    raw["tool_calls"][0]["result"]["data"] = "{}"
    assert _check(raw)["rows"] == [{**item, "also_localized": False}]


def test_an_unreadable_final_report_keeps_the_earlier_warning_separate():
    raw = _raw([table(pattern="null")])
    raw["messages"][-1]["content"] = raw["result"] = "private-malformed"
    view = _check(raw)
    assert view["reference"] == "tool_only"
    assert view["rows"][0]["also_localized"] is None


def test_parallel_and_delayed_replies_map_by_identifier(tmp_path, monkeypatch, capsys):
    raw = _raw([table(pattern="null"), table(pattern="null")], [table(pattern="null")])
    raw["messages"][4], raw["messages"][5] = raw["messages"][5], raw["messages"][4]
    raw["tool_calls"].reverse()
    source = tmp_path / replay.trajectory_cost.FILES[0]
    source.write_text(json.dumps(raw), encoding="utf8")
    monkeypatch.setattr(replay.trajectory_cost, "sources", lambda _: [source])
    monkeypatch.setattr(replay.trajectory_cost, "FILES", (source.name,))
    dest = tmp_path / "out.json"
    args = ["--out", str(dest), "--table-filters"]
    assert replay.main(args) == 0
    report = json.loads(dest.read_bytes())
    assert json.loads(capsys.readouterr().out) == report["summary"]
    totals = report["summary"]["table_filters"]
    assert totals["suggestions"] == 3 and totals["new_decisions"] == 2 and totals["with_advice"] == 1
    assert totals["also_localized"] == 3
    rows = report["checks"][0]["table_filters"]["rows"]
    assert [(r["issued"], r["call"], r["visible_from"]) for r in rows] == [(1, 3, 3), (2, 2, 2), (3, 1, 3)]
    with pytest.raises(SystemExit):
        replay.main(args)
    assert json.loads(dest.read_bytes()) == report
