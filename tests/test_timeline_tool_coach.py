"""Offline coach entries on hand-built histories only. All inputs live in the test directory."""

import json
import re
from copy import deepcopy

import pytest
from test_endpoint_query import ADDRESS, BAD_IP, IP, OK, query
from test_query_visibility import PRIVATE
from test_table_columns import _REPAIRED, _service, _table
from test_tool_localization_query import _raw
from test_tool_localization_query import _table as manual
from test_trajectory_cost import SECRET

from scripts import tool_coach_replay
from scripts import trajectory_timeline as timeline
from scripts.trajectory_cost import FILES
from triage import log_arguments

_KEYS = ("issued", "call", "turn", "visible_from", "code", "action", "advice")


def _save(folder, raw, index=0):
    src = folder / FILES[index]
    src.write_text(json.dumps(raw), encoding="utf8")
    return src


def _mixed():
    raw = _raw(
        [_service(), query(IP, err=BAD_IP)],
        [query(ADDRESS, OK), _table("services", _REPAIRED, count=1)],
        [query(ADDRESS, OK), manual()],
    )
    raw["tool_calls"].reverse()
    return raw


def _run(src, **options):
    data = timeline.collect(src, include_coach=True, **options)
    assert data["coach"] is True
    [run] = data["runs"]
    for item in run["coach"]:
        assert set(item) == set(_KEYS) and item["advice"].strip()
    return run


@pytest.mark.parametrize("queries", [True, False])
def test_only_explicit_opt_in_adds_advice_and_separate_matching_requests(tmp_path, queries):
    raw = _mixed()
    src = _save(tmp_path, raw)
    ordinary = timeline.collect(src, include_queries=queries)
    assert "coach" not in ordinary
    [untouched] = ordinary["runs"]
    assert "coach" not in untouched and "coach_matches" not in untouched
    expanded = _run(src, include_queries=queries)
    assert {k: v for k, v in expanded.items() if k not in {"coach", "coach_matches"}} == untouched
    expected = tool_coach_replay.review(raw)["rows"]
    assert expanded["coach"] == [{key: row[key] for key in _KEYS} for row in expected]
    assert [(r["issued"], r["call"], r["action"]) for r in expanded["coach"]] == [
        (1, 6, "preview"),
        (2, 5, "preview"),
        (6, 1, "manual"),
    ]
    assert expanded["coach_matches"] == {"6": [3], "5": [4, 2]}
    assert json.loads(src.read_bytes()) == raw


def test_build_embeds_the_same_safe_payload_without_original_arguments_or_outcome_labels(tmp_path):
    raw = _mixed()
    raw["private"] = "</script><script>throw 'private-payload'</script>"
    src = _save(tmp_path, raw)
    out = tmp_path / "preview.html"
    stats = timeline.build(src, out, include_coach=True)
    assert (stats["runs"], stats["turns"], stats["calls"]) == (1, 4, 6)
    text = out.read_text(encoding="utf8")
    payload = re.search(r'id="data">(.*?)</script>', text).group(1)
    assert json.loads(payload) == json.loads(json.dumps(timeline.collect(src, include_coach=True)))
    for marker in (
        PRIVATE,
        SECRET,
        "private-payload",
        "private-value",
        "SYNTH_1",
        "PORT_27",
        "invalid array index",
        "Cannot index string",
        "tool_call_id",
        "jq_expr",
        ".spec.ports",
        "also_localized",
        "same_request",
    ):
        assert marker not in payload
    with pytest.raises(FileExistsError):
        timeline.build(src, out, include_coach=True)
    assert out.read_text(encoding="utf8") == text


def test_delay_excludes_matches_already_sent_before_the_error_arrives(tmp_path):
    good = query(ADDRESS, OK)
    raw = _raw([query(IP, err=BAD_IP), good], [good], [good])
    messages = raw["messages"]
    messages[4], messages[5] = messages[5], messages[4]
    run = _run(_save(tmp_path, raw))
    [item] = run["coach"]
    assert (item["issued"], item["call"], item["turn"], item["visible_from"]) == (1, 1, 1, 3)
    assert run["coach_matches"] == {"1": [4]}


def test_later_saved_disagreement_does_not_erase_or_rewrite_the_original_advice(tmp_path):
    raw = _raw([query(IP, err=BAD_IP)])
    original = _run(_save(tmp_path, raw))
    raw["tool_calls"][0]["result"]["data"] = "{}"
    [row] = tool_coach_replay.review(raw)["rows"]
    assert row["also_localized"] is False
    stale = _run(_save(tmp_path, raw))
    assert stale["coach"] == original["coach"] == [{k: row[k] for k in _KEYS}]
    assert stale["coach_matches"] == {}


def test_a_matching_request_says_nothing_about_success_and_only_changes_the_match_index(tmp_path):
    changed = _raw([query(IP, err=BAD_IP)], [query(ADDRESS + " ", OK)])
    empty = _raw([query(IP, err=BAD_IP)], [query(ADDRESS)])
    before = _run(_save(tmp_path, changed))
    after = _run(_save(tmp_path, empty))
    assert before["coach"] == after["coach"]
    assert before["coach_matches"] == {} and after["coach_matches"] == {"1": [2]}


def test_no_error_yields_an_empty_coach_list_and_no_matching_requests(tmp_path):
    run = _run(_save(tmp_path, _raw([query(ADDRESS, OK)])))
    assert run["coach"] == [] and run["coach_matches"] == {}


@pytest.mark.parametrize("damage", ["compressed", "conflict", "duplicate", "wrong_tool", "assisted"])
def test_a_single_unverifiable_record_fails_before_publishing_any_timeline(tmp_path, damage):
    raw = _mixed()
    if damage == "compressed":
        raw["num_compactions"] = 1
    elif damage == "conflict":
        raw["conversation_history"] = deepcopy(raw["messages"])
        raw["conversation_history"][3]["content"] = PRIVATE
    elif damage == "duplicate":
        raw["tool_calls"][0]["tool_call_id"] = raw["tool_calls"][1]["tool_call_id"]
    elif damage == "wrong_tool":
        raw["tool_calls"][0]["tool_name"] = "fetch_pod_logs"
    else:
        raw["log_feedback_mode"] = log_arguments.HINT_MODE
    with pytest.raises(ValueError):
        tool_coach_replay.review(raw)
    src = _save(tmp_path, raw)
    out = tmp_path / "invalid.html"
    with pytest.raises(ValueError):
        timeline.build(src, out, include_coach=True)
    assert not out.exists()


def test_the_last_bad_run_blocks_an_otherwise_complete_synthetic_directory(tmp_path, monkeypatch):
    good = _mixed()
    _save(tmp_path, good)
    _save(tmp_path, {**good, "num_compactions": 1}, index=1)
    monkeypatch.setattr("scripts.trajectory_cost.FILES", FILES[:2])
    out = tmp_path / "test.html"
    assert len(timeline.collect(tmp_path)["runs"]) == 2
    with pytest.raises(ValueError):
        timeline.build(tmp_path, out, include_coach=True)
    assert not out.exists()


def test_tool_only_review_keeps_the_terminal_report_abstained(tmp_path):
    raw = _raw([query(IP, err=BAD_IP)])
    raw["result"] = raw["messages"][-1]["content"] = '{"root_causes": ['
    assert tool_coach_replay.review(raw)["reference"] == "tool_only"
    run = _run(_save(tmp_path, raw))
    assert run["state"] == "abstain"
    [item] = run["coach"]
    assert item["code"] == "jq_index" and item["visible_from"] == run["turns"]


def test_coach_coordinates_must_still_agree_with_the_independent_timeline(tmp_path, monkeypatch):
    raw = _mixed()
    stale = tool_coach_replay.review(raw)
    stale["rows"][0]["visible_from"] += 1
    monkeypatch.setattr(tool_coach_replay, "review", lambda _: stale)
    out = tmp_path / "stale.html"
    with pytest.raises(ValueError):
        timeline.build(_save(tmp_path, raw), out, include_coach=True)
    assert not out.exists()


def test_only_retrospective_view_marks_a_nonempty_query_that_removed_target_columns(tmp_path):
    from test_table_columns import _REDUCED

    raw = _raw([_service()], [_table("services", _REDUCED, count=3)])
    raw["tool_calls"].reverse()
    src = _save(tmp_path, raw)
    run = _run(src)
    assert run["coach_dropped"] == {"2": [{"call": 1, "count": 3, "columns": [2, 4]}]}
    assert run["coach_matches"] == {}
    assert "#1" not in run["coach"][0]["advice"]
    assert "coach_dropped" not in timeline.collect(src)["runs"][0]


def test_revised_and_reduced_tables_remain_distinct_in_one_investigation(tmp_path):
    from test_table_columns import _REDUCED

    raw = _raw([_service()], [_table("services", _REDUCED, count=2)], [_table("services", _REPAIRED, count=1)])
    run = _run(_save(tmp_path, raw))
    assert run["coach_dropped"]["1"] == [{"call": 2, "count": 2, "columns": [2, 4]}]
    assert run["coach_matches"] == {"1": [3]}
