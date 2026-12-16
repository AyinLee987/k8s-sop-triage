"""Synthetic replay checks. No grade file or investigation directory needed."""

import json
import re
from copy import deepcopy

import pytest
from test_dispatch_comparison import _mixed
from test_endpoint_dispatch import _bad
from test_endpoint_evidence import MEMBERS, READY, WAITING
from test_endpoint_query import query
from test_endpoint_retry import BOTH, FINAL, PORTS
from test_query_visibility import PRIVATE
from test_table_dispatch import _reduced, _service
from test_timeline_tool_coach import _save
from test_tool_coach_query import _BAD_EXPR, COMPILE, entry
from test_tool_localization_query import _raw
from test_trajectory_cost import SECRET

from scripts import timeline_dispatch, trajectory_timeline
from triage import trajectory, turn_replay


def _replay(raw):
    return turn_replay.project(raw, trajectory.review(raw))


def _project(raw):
    original = deepcopy(raw)
    replay = _replay(raw)
    unchanged = deepcopy(replay)
    data = timeline_dispatch.project(raw, replay)
    assert raw == original and replay == unchanged
    return data


def test_prior_numbers_link_to_visible_receipts_even_when_archive_order_is_reversed():
    projected = _project(_mixed())
    assert projected["order"] == [6, 5, 4, 3, 2, 1]
    pairs = projected["pairs"]
    assert [(p["issued"], p["position"], p["call"], p["before"]["prior"]) for p in pairs] == [
        (1, 1, 6, []),
        (3, 3, 4, []),
        (4, 1, 3, []),
        (5, 2, 2, [6]),
        (6, 3, 1, [4]),
    ]
    assert [p["turn"] for p in pairs] == [1, 1, 2, 2, 2]
    assert all(p["visible_from"] == p["turn"] + 1 for p in pairs)
    assert [p["receipt"]["check"] for p in pairs] == ["exact", "exact", None, None, None]
    assert [p["receipt"]["code"] for p in pairs] == ["jq_index", "columns", None, "jq_index", None]
    assert all(set(p["before"]) == {"category", "reason", "action", "advice", "prior"} for p in pairs)
    raw = _mixed()
    for start in (3, 7):
        raw["messages"][start : start + 3] = reversed(raw["messages"][start : start + 3])
    assert _project(raw) == projected


def test_changing_reply_changes_only_its_receipt():
    first = _project(_mixed())
    second = _project(_mixed(successful=True))
    assert second != first
    assert second["pairs"][3]["receipt"]["code"] is None
    second["pairs"][3]["receipt"] = first["pairs"][3]["receipt"]
    assert first == second


def test_later_only_hint_is_never_a_pending_decision():
    raw = _raw([entry(expr=_BAD_EXPR, error=COMPILE)])
    [item] = _project(raw)["pairs"]
    assert item["before"] is None and item["receipt"]["code"] == "jq_syntax"
    assert _project(_raw([query(".items")])) == {"order": [1], "pairs": []}


@pytest.mark.parametrize("coach,queries", [(False, False), (True, True), (False, True), (True, False)])
def test_html_contains_only_local_coordinates_and_fixed_notices_when_enabled(tmp_path, coach, queries):
    raw = _mixed()
    raw["private"] = "</script><script>throw 'private-marker'</script>"
    src = _save(tmp_path, raw)
    options = {"include_coach": coach, "include_queries": queries}
    default = trajectory_timeline.collect(src, **options)
    assert "dispatch" not in default and "dispatch" not in default["runs"][0]
    assert "pendingTools" not in trajectory_timeline.render(default)
    out = tmp_path / "early.html"
    counts = trajectory_timeline.build(src, out, include_dispatch=True, **options)
    assert counts == {"runs": 1, "turns": 3, "calls": 6}
    html = out.read_text(encoding="utf8")
    assert "pendingTools" in html
    data = json.loads(re.search(r'id="data">(.*?)</script>', html).group(1))
    assert data.pop("dispatch") is True
    assert data["runs"][0].pop("dispatch") == _project(raw)
    assert data == json.loads(json.dumps(default))
    for marker in [
        PRIVATE,
        SECRET,
        "tool_call_id",
        "private-other",
        "private-marker",
        "Cannot index string",
        ".spec.ports",
    ]:
        assert marker not in html
    with pytest.raises(FileExistsError):
        trajectory_timeline.build(src, out, include_dispatch=True, **options)
    assert out.read_text(encoding="utf8") == html


@pytest.mark.parametrize("key,value", [("call", True), ("turn", 2.0), ("visible_from", 4), ("call", 2)])
def test_ambiguous_replay_coordinates_fail_closed(key, value):
    raw = _mixed()
    replay = _replay(raw)
    replay["events"][0][key] = value
    with pytest.raises(ValueError):
        timeline_dispatch.project(raw, replay)


@pytest.mark.parametrize("bad", ["duplicate", "alias", "compacted", "history", "ambiguous"])
def test_conflicts_block_the_entire_export(tmp_path, bad):
    raw = _mixed()
    if bad == "duplicate":
        raw["tool_calls"][1]["tool_call_id"] = raw["tool_calls"][0]["tool_call_id"]
    elif bad == "alias":
        raw["tool_calls"][2]["result"]["tool_name"] = "private-other"
    elif bad == "compacted":
        raw["num_compactions"] = 1
    elif bad == "history":
        raw["conversation_history"] = deepcopy(raw["messages"])
        raw["conversation_history"][2]["tool_calls"][0]["id"] = "private-conflict"
    else:
        raw["messages"][2]["tool_calls"][0]["arguments"] = "private-other"
    out = tmp_path / "absent.html"
    with pytest.raises(ValueError):
        trajectory_timeline.build(_save(tmp_path, raw), out, include_dispatch=True)
    assert not out.exists()


def test_a_malformed_argument_string_keeps_its_slot_without_a_fabricated_pair(tmp_path):
    raw = _mixed()
    raw["messages"][2]["tool_calls"][0]["function"]["arguments"] = '{"private-other":NaN}'
    data = trajectory_timeline.collect(_save(tmp_path, raw), include_dispatch=True)
    [run] = data["runs"]
    assert run["dispatch"]["order"][0] == 6
    assert run["replay"]["events"][5]["invalid_arguments"] is True
    assert not any(6 == p["call"] for p in run["dispatch"]["pairs"])
    assert "private-other" not in trajectory_timeline.render(data)


def test_quiet_receipts_keep_verified_counts_and_dropped_positions_even_without_query_review(tmp_path):
    raw = _raw([_service()], [_reduced(count=2)])
    raw["tool_calls"].reverse()
    data = trajectory_timeline.collect(_save(tmp_path, raw), include_dispatch=True)
    run = data["runs"][0]
    assert "query_facts" not in run["replay"]["events"][0]
    earlier, reduced = run["dispatch"]["pairs"]
    assert "facts" not in earlier["receipt"]
    assert reduced["call"] == 1 and reduced["before"]["prior"] == [2]
    assert reduced["receipt"]["facts"] == {
        "kind": "reduced_table",
        "columns": [2, 4],
        "count": 2,
        "filtered": False,
    }
    assert "facts" not in reduced["before"]


def test_endpoint_counts_require_matching_members_and_keep_multiple_distinct_losses():
    fewer = MEMBERS.replace(",p:.ports", "")
    raw = _raw([_bad(BOTH)], [query(fewer, [{"e": [READY, WAITING]}])])
    facts = _project(raw)["pairs"][-1]["receipt"]["facts"]
    assert facts == {
        "kind": "slices",
        "count": 1,
        "slice_rows": 1,
        "address_entries": 2,
        "ready_addressed": 1,
        "slices_with_ports": 0,
        "joint_ready": 0,
        "dropped": ["ports"],
    }
    final = _project(_raw([_bad(BOTH)], [query(FINAL, PORTS)]))["pairs"][-1]
    assert final["before"]["reason"] == "character_length"
    result = final["receipt"]["facts"]
    assert result["dropped"] == ["address"] and result["slices_with_ports"] == 1
    assert result["joint_ready"] == 0
    assert PRIVATE not in json.dumps(result)


@pytest.mark.parametrize(
    "total,matched,excluded,stage",
    [(0, 0, 0, "source"), (30, 0, 0, "include"), (30, 12, 12, "exclude"), (30, 12, 4, "time")],
)
def test_empty_page_is_explained_by_current_observation_only(total, matched, excluded, stage):
    expected = {"total": total, "matched": matched, "excluded": excluded}
    event = {"empty": {**expected, "extra": PRIVATE}, "log_plan": {"bounds": [34, 45]}}
    assert timeline_dispatch._log_facts(event) == {"kind": "empty", "stage": stage, **expected}
    assert _project(_mixed())["pairs"][2]["receipt"]["facts"]["stage"] == "exclude"


def test_uncertain_and_nonempty_pages_are_not_counted_as_empty_or_refused():
    repeat = {"log_reply": {"repeat_text": True}}
    assert timeline_dispatch._log_facts(repeat) == {"kind": "repeat_text"}
    assert timeline_dispatch._log_facts({"log_plan": {"bounds": [0, 0]}}) is None
    assert timeline_dispatch._facts({**repeat, "response": "conflict"}, {}, {}, {}) is None
    current = {"shown": 1, "available": 32, "total": 1200}
    assert timeline_dispatch._log_facts({"log_reply": {**current, "extra": PRIVATE}}) == {
        "kind": "page",
        **current,
    }
    with pytest.raises(ValueError):
        timeline_dispatch._log_facts({"empty": {"total": 3, "matched": True, "excluded": 0}})


def test_a_list_with_no_items_does_not_confirm_a_bad_address_index():
    raw = _raw([query(BOTH)])
    [item] = _project(raw)["pairs"]
    assert item["receipt"] == {
        "code": None,
        "check": "untested_address",
        "facts": {"kind": "query", "count": 0},
    }
