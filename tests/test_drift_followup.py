"""No production data. Compare later same-target attempts against narrower observations."""

import json
from copy import deepcopy

import pytest
from test_decision_selectors import _error
from test_endpoint_query import ADDRESS, BAD_IP, IP, OK, query
from test_log_arguments import FIXED, SECRET, broken
from test_table_columns import _REDUCED, _REPAIRED, _service, _table
from test_table_literals import table
from test_tool_followup_log import example
from test_tool_localization_query import _raw

from scripts import drift_followup as follow


def _check(raw, *, archive=False):
    before = deepcopy(raw)
    h = raw["messages"]
    result = follow.audit(h, raw["tool_calls"]) if archive else follow.inspect(h)
    assert raw == before
    text = json.dumps(result)
    for value in (FIXED["pod_name"], SECRET, "private", "SYNTH", "metadata.", "tool_call_id", "boutique"):
        assert value not in text
    return result["rows"]


def test_first_attempt_empty_verification_and_later_exact_are_distinct():
    raw = example({}, {"limit": 60}, {}, {})
    raw["messages"][3]["content"] = "not a receipt"
    (row,) = _check(raw)
    assert row["first_query"] == [2]
    assert row["first_rows"] == row["first_text"] == [3]
    assert row["first_narrow"] == [4]
    assert row["peers"][0]["state"] == "unverified"
    assert row["peers"][1]["changed"] == ["limit"]
    assert row["peers"][2]["test"] == "if_quoted"
    assert row["peers"][2]["hits"] == 1


def test_unverifiable_origin_has_no_confirmed_narrow_followup():
    raw = example()
    raw["messages"][1]["content"] = "unverified"
    (row,) = _check(raw)
    assert row["origin"] == "unverified" and row["first_rows"] == [2] and not row["first_narrow"]


def test_parallel_and_different_targets_are_never_a_reaction():
    (row,) = _check(example(same_turn=True))
    assert not row["opportunity"] and not row["first_query"]
    assert row["peers"][0]["phase"] == "parallel"
    (row,) = _check(example({"pod_name": "shippingservice-b"}))
    assert row["opportunity"] and not row["peers"]


def test_missing_value_cannot_be_filled_even_by_an_apparent_exact_match():
    (row,) = _check(example({"filter": None}, first=broken(replacement="")))
    assert row["first_rows"] == [2]
    assert not (row["first_narrow"] or row["first_text"])
    assert "changed" not in row["peers"][0]
    assert row["peers"][0]["test"] == "missing_value"


def test_archive_proof_is_independent_from_visible_success():
    raw = example()
    (row,) = _check(raw, archive=True)
    assert row["archive"] == 1 and row["peers"][0]["archive"] == 2
    raw["tool_calls"][1]["result"]["data"] += "tampered"
    with pytest.raises(ValueError):
        _check(raw, archive=True)


def test_dropping_bad_columns_produces_data_without_repair():
    raw = _raw(
        [_service()], [_table("services", _REDUCED, count=2)], [_table("services", _REPAIRED, count=1)]
    )
    (row,) = _check(raw)
    assert row["origin"] == "diagnostic"
    assert row["first_rows"] == [2] and row["first_narrow"] == [3]
    assert row["peers"][0]["relation"] == "drop_columns"


def test_parallel_selector_errors_share_two_later_results_and_keep_ties():
    err = table(field="null", error=_error())
    raw = _raw([err, err], [table()], [table("x"), table("y")])
    result = follow.inspect(raw["messages"])
    assert len(result["rows"]) == 2
    for row in _check(raw):
        assert row["first_query"] == [3] and row["peers"][1]["state"] == "empty"
        assert row["first_rows"] == row["first_narrow"] == [4, 5]
    counts = follow.count(result)
    assert counts["nonempty_links"] == 4 and counts["distinct_later_pages"] == 2


def test_address_evidence_follows_the_repeat_not_the_first_error():
    bad, good = query(IP, err=BAD_IP), query(ADDRESS, OK)
    (row,) = _check(_raw([bad], [bad, good], [bad]))
    assert row["issued"] == 2 and row["first_query"] == [4] and not row["first_rows"]
    assert [p["phase"] for p in row["peers"]] == ["earlier", "parallel", "later"]
    assert row["peers"][-1]["state"] == "diagnostic"
    (row,) = _check(_raw([bad], [bad], [good]))
    assert row["first_narrow"] == [3] and row["peers"][-1]["address_seen"]


def test_json_delta_never_coerces_types_or_fills_missing_slots():
    assert follow._changed({"x": False, "y": None}, {"x": 0}) == ["x", "y"]


@pytest.mark.parametrize("kind", ["table", "jq"])
def test_empty_argument_client_success_only_verifies_diagnostic(kind):
    from test_query_arguments_history import _control, _history

    raw = _history([kind], [_control(kind, rows=1)])
    (row,) = _check(raw, archive=True)
    assert row["origin"] == "diagnostic" and row["first_narrow"] == [2]
    raw["tool_calls"][0]["result"]["data"] += "tampered"
    with pytest.raises(ValueError):
        _check(raw, archive=True)


def test_table_uses_issue_and_visibility_clocks_and_no_request_text():
    raw = example({"limit": 60})
    record = follow.inspect(raw["messages"])
    text = follow.render({"counts": follow.count(record), "records": {"demo": record}})
    assert "demo | #1（1） | JSON 参数 | #2（2） | #2（3） | 含原词，另改参数" in text
    assert "demo #1 | 包含词 | #2 的 1/1 行 | —" in text
    assert not any(token in text for token in (SECRET, FIXED["pod_name"], "private", "tool_call_id"))


def _summary_row(raw):
    record = follow.inspect(raw["messages"])
    before = deepcopy(record)
    text = follow.render({"counts": follow.count(record), "records": {"demo": record}})
    assert record == before
    [line] = [line for line in text.splitlines() if line.startswith("| demo |")]
    return line


def test_later_narrow_query_is_not_credited_to_the_first_page():
    raw = _raw(
        [_service()], [_table("services", _REDUCED, count=2)], [_table("services", _REPAIRED, count=1)]
    )
    assert _summary_row(raw).endswith("| #2（2） | #2（3） | 删掉了原列 | #3（4） |")
    assert _summary_row(example({"limit": 60}, {})).endswith(
        "| #2（2） | #2（3） | 含原词，另改参数 | #3（4） |"
    )


@pytest.mark.parametrize("reverse", [True, False])
def test_two_nonempty_pages_in_the_same_batch_have_separate_edits(reverse):
    raw = _raw([_service()], [_table("services", _REDUCED, count=2), _table("services", _REPAIRED, count=1)])
    if reverse:
        raw["messages"][-3:-1] = reversed(raw["messages"][-3:-1])
    assert _summary_row(raw).endswith("| #2、#3（3） | #2 删掉了原列，#3 只改指定项 | #3（3） |")


def test_log_hit_on_another_page_does_not_change_first_page_description():
    record = follow.inspect(example({"limit": 60}, {})["messages"])
    (row,) = record["rows"]
    row["first_text"] = [3]
    row["peers"][0]["hits"] = 0
    text = follow.render({"counts": follow.count(record), "records": {"demo": record}})
    assert "| #2（3） | 可核行未命中 | #3（4） |" in text
    assert "demo #1 | 包含词 | #3 的 1/1 行" in text


def test_exclusion_only_and_literal_null_do_not_count_as_ordinary_inclusion():
    def predicate(include, exclude):
        args = dict(FIXED, filter=include, exclude_filter=exclude)
        return follow._predicate(follow.Read({}, "fetch_pod_logs", args, None, "empty", {}))

    assert predicate(None, "avoid") == "exclude_only"
    assert predicate("null", "null") == "literal_null"
    assert predicate(None, None) == "none"
    assert predicate("need", "avoid") == "include"
