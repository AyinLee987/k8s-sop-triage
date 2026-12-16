"""Replay only synthetic conversations. Prefix advice and retrospective evidence stay distinct."""

import json
from copy import deepcopy

import pytest
from test_query_arguments import _FILTER, _LABEL
from test_query_arguments_history import _control, _history
from test_query_comparison import KIND, MISSING
from test_query_visibility import PRIVATE
from test_review_tool_localization import _batch
from test_tool_localization_query import _table
from test_trajectory_cost import SECRET

from scripts import review_pairs, trajectory_cost
from scripts import tool_coach_replay as replay
from triage import query_arguments, tool_coach


def _private_free(text):
    for token in (
        _FILTER,
        _LABEL,
        PRIVATE,
        SECRET,
        KIND,
        MISSING,
        "private-",
        "tool_call_id",
        "root_causes",
        ".metadata.name",
        ".spec.",
        "jq_expr",
        "boutique",
    ):
        assert token not in text


def _review(raw):
    original = deepcopy(raw)
    baseline = replay.review(raw)
    assert "query_arguments" not in baseline
    result = replay.review(raw, query_arguments=True)
    assert raw == original
    _private_free(json.dumps(result, ensure_ascii=False, allow_nan=False))
    extra = result.pop("query_arguments")
    assert result == baseline
    return extra


@pytest.mark.parametrize(
    "turns,relation",
    [
        ([["table"], [_table()]], "earlier"),
        ([["jq", _table()]], "same"),
        ([[_table()], ["table"]], "later"),
        ([["jq"]], "new"),
        ([[_table()]], "none"),
        ([[_control("table")]], "none"),
    ],
)
def test_first_visible_comparison_is_optional_and_separate_from_the_existing_output(turns, relation):
    extra = _review(_history(*turns))
    assert extra["first_vs_v1"] == relation
    assert extra["reference"] == "ready" and extra["reference_only"] == []
    assert bool(extra["rows"]) == (relation != "none")


def test_a_late_argument_reply_can_follow_a_v1_error_even_when_issued_first():
    raw = _history(["jq", _control("table")], [_table()], [_control("jq")])
    messages = raw["messages"]
    messages.insert(-1, messages.pop(4))
    extra = _review(raw)
    assert extra["first_vs_v1"] == "later"
    (row,) = extra["rows"]
    assert (row["issued"], row["turn"], row["visible_from"], row["at_final"]) == (1, 1, 4, True)
    assert row["already_calls"] == [4]


def test_parallel_advice_keeps_issuance_order_and_maps_each_id_to_its_archive_slot():
    raw = _history(["jq", _table(), "table"], [_control("table")])
    raw["tool_calls"].reverse()
    first, second = _review(raw)["rows"]
    assert [(r["issued"], r["call"], r["field"]) for r in (first, second)] == [
        (1, 4, "label_selector"),
        (3, 2, "filter_pattern"),
    ]
    for row in first, second:
        assert row["code"] == "query_unquoted" and row["action"] == "preview"
        assert row["already_issued"] == row["already_calls"] == []
        assert row["edits"] == ["quote_value"] and row["field"] in row["advice"]
        assert row["also_localized"] is True and row["at_final"] is False


@pytest.mark.parametrize("kind", ["table", "jq"])
def test_already_sent_includes_failed_and_parallel_requests_but_not_future_matches(kind):
    raw = _history([kind, _control(kind)], [_control(kind)], [_control(kind)])
    messages = raw["messages"]
    messages[4], messages[5] = messages[5], messages[4]
    raw["tool_calls"][1]["result"]["status"] = "error"
    raw["tool_calls"].reverse()
    (offline,) = query_arguments.inspect(raw)["rows"]
    assert offline["earlier"] == [2]
    (row,) = _review(raw)["rows"]
    assert (row["call"], row["visible_from"], row["action"]) == (4, 3, "verify")
    assert row["already_issued"] == [2, 3] and row["already_calls"] == [3, 2]
    assert row["also_localized"] is True and row["edits"] == []


def test_advice_only_sees_conversation_prefixes_and_never_reads_the_next_decision(monkeypatch):
    raw = _history(["jq"], [_control("jq")], ["table"])
    messages = raw["messages"]
    expected = [messages[:i] for i, m in enumerate(messages) if m["role"] == "assistant"]
    observed = []
    advise = tool_coach.advise_query_arguments

    def watch(prefix):
        assert list(prefix) in expected
        observed.append(deepcopy(list(prefix)))
        return advise(prefix)

    monkeypatch.setattr(tool_coach, "advise_query_arguments", watch)
    replay.review(raw)
    assert not observed
    first, last = replay.review(raw, query_arguments=True)["query_arguments"]["rows"]
    assert all(prefix in observed for prefix in expected if prefix[-1]["role"] == "tool")
    assert first["action"] == "preview" and first["already_calls"] == []
    assert not first["at_final"] and last["at_final"]


def test_archive_parameters_cannot_erase_a_visible_preview_or_change_the_time_comparison():
    raw = _history(["table"], [_table()])
    before = _review(raw)
    (row,) = before["rows"]
    assert row["also_localized"] is True
    raw["tool_calls"][0]["result"]["params"] = {"kind": "private-resource"}
    assert _review(raw) == {**before, "rows": [{**row, "also_localized": False}]}


def test_unverified_final_answer_cannot_retroactively_veto_a_visible_preview():
    raw = _history(["jq"])
    before = _review(raw)
    (row,) = before["rows"]
    raw["result"] = raw["messages"][-1]["content"] = "private-malformed"
    assert _review(raw) == {**before, "reference": "abstain", "rows": [{**row, "also_localized": None}]}


def test_user_interruption_between_replies_keeps_the_closed_group_in_reference_only():
    raw = _history(["jq", "table"])
    raw["messages"].insert(4, {"role": "user", "content": "private-interruption"})
    raw["tool_calls"].reverse()
    extra = _review(raw)
    assert extra["reference_only"] == [1]
    (row,) = extra["rows"]
    assert (row["call"], row["issued"], row["kind"]) == (2, 1, "jq")


def test_private_preview_does_not_enter_the_blind_reports_or_v1_tool_labels(tmp_path):
    raw = _history(["jq"], [_table()])
    assert _review(raw)["first_vs_v1"] == "earlier"
    src, batch, ticket = _batch(tmp_path, raw)
    sheet = tmp_path / "blind"
    review_pairs.prepare(batch, sheet, source=src, tool_evidence=True)
    key = json.loads((sheet / "private.json").read_bytes())
    first = key["runs"][ticket]["tool_evidence"]["first"]
    assert [hit["call"] for hit in first] == [2]
    for name in ("reports.json", "grades.json", "first-errors.json"):
        text = (sheet / name).read_text(encoding="utf8")
        for token in (
            _LABEL,
            "query_unquoted",
            "query_arguments",
            "already_issued",
            "quote_value",
            "label_selector",
        ):
            assert token not in text


def test_cli_aggregates_only_synthetic_sources_and_preserves_the_original_report(tmp_path, monkeypatch, capsys):
    records = [_history(["jq", "table", _table()]), _history([_control("table"), "table"]), _history(["jq"])]
    records[-1]["result"] = records[-1]["messages"][-1]["content"] = "private-malformed"
    names = trajectory_cost.FILES[: len(records)]
    paths = [tmp_path / name for name in names]
    for path, raw in zip(paths, records, strict=True):
        path.write_text(json.dumps(raw), encoding="utf8")
    monkeypatch.setattr(trajectory_cost, "DEFAULT", tmp_path)
    monkeypatch.setattr(trajectory_cost, "FILES", names)
    monkeypatch.setattr(trajectory_cost, "sources", lambda _: paths)
    old = replay.audit()
    dest = tmp_path / "audit.json"
    args = ["--query-arguments", "--out", str(dest)]
    assert replay.main(args) == 0
    text = dest.read_text(encoding="utf8")
    captured = capsys.readouterr()
    _private_free(text + captured.out + captured.err)
    saved = json.loads(text)
    assert json.loads(captured.out) == saved["summary"]
    totals = saved["summary"].pop("query_arguments")
    assert (totals["suggestions"], totals["decisions"], totals["with_advice"]) == (4, 3, 3)
    assert totals["actions"] == {"preview": 3, "verify": 1}
    assert totals["also_localized"] == 3 and totals["unverified"] == 1
    assert [r.pop("query_arguments")["first_vs_v1"] for r in saved["checks"]] == ["same", "new", "new"]
    assert saved == old
    with pytest.raises(SystemExit) as exc:
        replay.main(args)
    assert exc.value.code == 2 and dest.read_text(encoding="utf8") == text
