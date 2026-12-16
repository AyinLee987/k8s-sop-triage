"""Replay synthetic decision boundaries without loading any historical runs."""

import json
from copy import deepcopy

import pytest
from test_endpoint_query import ADDRESS, BAD_IP, IP, OK, query
from test_query_visibility import PRIVATE
from test_table_columns import _REPAIRED, _service, _table
from test_tool_localization_query import _raw
from test_tool_localization_query import _table as generic
from test_trajectory_cost import SECRET

from triage import tool_coach


@pytest.fixture
def replay():
    from scripts import tool_coach_replay

    return tool_coach_replay


def _review(replay, raw):
    original = deepcopy(raw)
    result = replay.review(raw)
    assert raw == original
    text = json.dumps(result, ensure_ascii=False, allow_nan=False)
    for marker in (
        PRIVATE,
        SECRET,
        "private-filter",
        "private-value",
        "tool_call_id",
        "SYNTH_1",
        "PORT_27",
        "invalid array index",
        "Cannot index",
        ".spec.",
        ".items",
        "jq_expr",
        "root_causes",
    ):
        assert marker not in text
    return result


def test_concurrent_advice_uses_issue_order_but_comparisons_refer_to_archive_positions(replay):
    raw = _raw(
        [_service(), query(IP, err=BAD_IP)],
        [query(ADDRESS, OK), _table("services", _REPAIRED, count=1)],
        [query(ADDRESS, OK), generic()],
    )
    raw["tool_calls"].reverse()
    result = _review(replay, raw)
    assert (result["turns"], result["requests"]) == (4, 6)
    assert (result["reordered"], result["wrong_tool"]) == (6, 2)
    rows = result["rows"]
    assert [(r["issued"], r["call"], r["code"], r["turn"], r["visible_from"]) for r in rows] == [
        (1, 6, "columns", 1, 2),
        (2, 5, "jq_index", 1, 2),
        (6, 1, "columns", 3, 4),
    ]
    assert [(r["action"], r["edits"]) for r in rows] == [
        ("preview", ["service_columns"]),
        ("preview", ["drop_ip"]),
        ("manual", []),
    ]
    assert [r["same_request"] for r in rows] == [[3], [4, 2], []]
    assert [r["at_final"] for r in rows] == [False, False, True]


def test_reordering_calls_of_one_tool_does_not_invent_a_tool_name_mismatch(replay):
    raw = _raw([query(IP, err=BAD_IP)], [query(ADDRESS, OK)])
    raw["tool_calls"].reverse()
    result = _review(replay, raw)
    assert result["reordered"] == 2 and result["wrong_tool"] == 0
    (row,) = result["rows"]
    assert row["call"] == 2 and row["same_request"] == [1]


def test_delayed_error_excludes_same_turn_and_already_issued_exact_matches(replay):
    fixed = query(ADDRESS, OK)
    raw = _raw([query(IP, err=BAD_IP), fixed], [fixed], [fixed])
    messages = raw["messages"]
    # The first request's error is the second reply of turn one. Delay it past turn two's dispatch.
    messages[4], messages[5] = messages[5], messages[4]
    result = _review(replay, raw)
    assert result["reordered"] == result["wrong_tool"] == 0
    (row,) = result["rows"]
    assert (row["issued"], row["turn"], row["visible_from"]) == (1, 1, 3)
    assert row["same_request"] == [4] and row["at_final"] is False


@pytest.mark.parametrize(
    "changes",
    [{"field": ""}, {"label": "app=private-filter"}, {"pattern": "private-value"}, {"namespace": "other"}],
)
def test_matching_column_text_alone_cannot_hide_a_changed_request(replay, changes):
    later = _table("services", _REPAIRED, count=1, **changes)
    (row,) = _review(replay, _raw([_service()], [later]))["rows"]
    assert row["same_request"] == [] and row["at_final"] is False


def test_equal_json_objects_match_but_a_different_projection_does_not(replay):
    raw = _raw([query(IP, err=BAD_IP)], [query(ADDRESS + " ", OK)], [query(ADDRESS, OK)])
    fn = raw["messages"][6]["tool_calls"][0]["function"]
    fn["arguments"] = json.dumps(dict(reversed(json.loads(fn["arguments"]).items())), indent=2)
    (row,) = _review(replay, raw)["rows"]
    assert row["same_request"] == [3]


def test_later_archive_data_cannot_erase_advice_that_was_visible_at_the_time(replay):
    raw = _raw([query(IP, err=BAD_IP)])
    (original,) = _review(replay, raw)["rows"]
    raw["tool_calls"][0]["result"]["data"] = "{}"
    (changed,) = _review(replay, raw)["rows"]
    assert original["also_localized"] is True
    assert changed == {**original, "also_localized": False}


def test_freeze_passes_only_prefixes_ending_before_an_assistant_decision(replay, monkeypatch):
    messages = _raw([_service(), query(IP, err=BAD_IP)], [generic()])["messages"]
    original = deepcopy(messages)
    expected = [messages[:i] for i, msg in enumerate(messages) if msg["role"] == "assistant"]
    observed = []
    advise = tool_coach.advise

    def watch(prefix):
        assert prefix in expected
        observed.append(deepcopy(prefix))
        return advise(prefix)

    monkeypatch.setattr(tool_coach, "advise", watch)
    replay._freeze(messages)
    assert messages == original
    assert all(prefix in observed for prefix in expected if prefix and prefix[-1]["role"] == "tool")


@pytest.mark.parametrize(
    "damage",
    [
        "missing_history",
        "compressed",
        "turn_count",
        "missing_final",
        "missing_reply",
        "orphan_reply",
        "missing_archive",
        "duplicate_archive",
        "unknown_archive_id",
        "wrong_archive_tool",
        "duplicate_request",
    ],
)
def test_an_incomplete_or_conflicting_archive_has_no_position_based_fallback(replay, damage):
    raw = _raw([_service(), query(IP, err=BAD_IP)])
    messages, calls = raw["messages"], raw["tool_calls"]
    if damage == "missing_history":
        del raw["messages"]
    elif damage == "compressed":
        raw["num_compactions"] = 1
    elif damage == "turn_count":
        raw["num_llm_calls"] += 1
    elif damage == "missing_final":
        messages.pop()
    elif damage == "missing_reply":
        messages.pop(3)
    elif damage == "orphan_reply":
        messages[3]["tool_call_id"] = "orphan"
    elif damage == "missing_archive":
        calls.pop()
    elif damage == "duplicate_archive":
        calls.append(deepcopy(calls[0]))
    elif damage == "unknown_archive_id":
        calls[0]["tool_call_id"] = "other"
    elif damage == "wrong_archive_tool":
        calls[0]["tool_name"] = calls[1]["tool_name"]
    else:
        messages[2]["tool_calls"][1]["id"] = calls[0]["tool_call_id"]
    with pytest.raises(ValueError):
        replay.review(raw)


def test_cli_writes_only_to_a_new_file_and_never_accepts_external_history(replay, monkeypatch, tmp_path):
    out = tmp_path / "checks.json"
    args = ["--out", str(out)]
    report = {"summary": {"runs": 1}, "checks": []}
    monkeypatch.setattr(replay, "audit", lambda: pytest.fail("unexpected audit"))
    with pytest.raises(SystemExit) as exc:
        replay.main([*args, "--source", "unused"])
    assert exc.value.code == 2 and not out.exists()
    monkeypatch.setattr(replay, "audit", lambda: report)
    assert replay.main(args) == 0 and json.loads(out.read_bytes()) == report
    out.write_bytes(b"existing result")
    monkeypatch.setattr(replay, "audit", lambda: pytest.fail("must refuse before the audit"))
    with pytest.raises(SystemExit) as exc:
        replay.main(args)
    assert exc.value.code == 2 and out.read_bytes() == b"existing result"


def test_cli_does_not_publish_an_incomplete_or_sensitive_audit(replay, monkeypatch, tmp_path, capsys):
    out = tmp_path / "invalid.json"

    def fail():
        raise ValueError(PRIVATE)

    monkeypatch.setattr(replay, "audit", fail)
    with pytest.raises(SystemExit) as exc:
        replay.main(["--out", str(out)])
    assert exc.value.code == 2 and not out.exists()
    captured = capsys.readouterr()
    assert not captured.out and PRIVATE not in captured.err
