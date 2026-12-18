"""Post-hint observations in fully synthetic, verified v4 investigations."""

import json
from collections import Counter
from copy import deepcopy

import pytest
from test_coach_followup import tag_history
from test_endpoint_query import ADDRESS, BAD_IP, IP, OK, REQUIRED, query
from test_endpoint_retry import BOTH, FINAL, PORTS
from test_log_arguments import FIXED, SECRET, broken
from test_query_comparison import COMPILE, ITERATE, SELECTOR, entry
from test_query_visibility import PRIVATE
from test_table_columns import _CASES, _table
from test_tool_followup_endpoint import _DATA, _DUAL
from test_tool_followup_log import _PRIVATE, example
from test_tool_localization_query import _BAD_EXPR, _raw
from test_tool_localization_query import _table as generic
from test_trajectory_cost import SECRET as CALL_MARKER

from triage import coach_experiment


def _review(raw, *calls, state="checked"):
    from triage import coach_followup

    tagged = tag_history(raw)
    assert coach_experiment.check(tagged, "tool-errors-v1") == (None, len(calls))
    before = deepcopy(tagged)
    result = coach_followup.audit(tagged)
    assert tagged == before
    text = json.dumps(result, allow_nan=False, ensure_ascii=False)
    for private in (
        CALL_MARKER,
        PRIVATE,
        _PRIVATE,
        SECRET,
        FIXED["pod_name"],
        FIXED["start_time"],
        "tool_call_id",
        "tool_coach_hint",
        "private-value",
        "private-filter",
        "invalid array index",
        "SYNTH_1",
        "BIND_9",
        ".spec.",
        ".items",
        "jq_expr",
        "8080",
        "LOG QUERY METADATA",
    ):
        assert private not in text
    rows = result["rows"]
    assert sorted(r["call"] for r in rows) == sorted(calls)
    links = Counter()
    for row in rows:
        assert row["evidence_state"] == state
        assert len(row["later"]) == len({r["call"] for r in row["later"]})
        for later in row["later"]:
            assert row["visible_from"] <= later["turn"] < later["visible_from"]
            links[later["call"]] += 1
    assert type(result["later_calls"]) is int and result["later_calls"] == len(links)
    assert result["shared_calls"] == sorted(n for n, count in links.items() if count > 1)
    return {row["call"]: row for row in rows}


def _evidence(row):
    # All links sampled here are successful or empty returns, never repeats of the failed input.
    for item in row["later"]:
        assert item["repeat"] is False and item["same_error"] is False
        assert type(item["same_preview"]) is bool
    return {item["call"]: (item["same_preview"], item["evidence"]) for item in row["later"]}


def test_log_request_match_and_changed_control_survive_archive_reordering_and_a_late_reply():
    raw = example({}, {"limit": 70})
    sent, error, exact, late, changed, early, final = raw["messages"]
    pause = {"role": "assistant", "content": "waiting"}
    raw["messages"] = [sent, error, exact, changed, early, pause, late, final]
    raw["tool_calls"].reverse()
    row = _review(raw, 3)[3]
    assert row["code"] == "log_unquoted"
    assert _evidence(row) == {2: (True, "log_page"), 1: (False, "log_changed")}
    assert {(r["call"], r["turn"], r["visible_from"]) for r in row["later"]} == {(2, 2, 5), (1, 3, 4)}


def test_one_log_reply_cannot_supply_the_intent_of_a_missing_value():
    raw = example()
    request, error = raw["messages"][:2]
    other = deepcopy(request["tool_calls"][0])
    other["id"] = "2"
    other["function"]["arguments"] = broken(replacement="")
    request["tool_calls"].append(other)
    raw["messages"].insert(1, {**error, "tool_call_id": "2", "content": error["content"].replace('"0"', '"2"')})
    raw["tool_calls"].append({**deepcopy(raw["tool_calls"][0]), "tool_call_id": "2"})
    rows = _review(raw, 1, 3)
    assert rows[3]["code"] == "log_missing_value"
    assert _evidence(rows[1]) == {2: (True, "log_page")}
    assert _evidence(rows[3]) == {2: (False, "log_unknown")}


def test_a_matching_log_request_with_an_unbound_result_still_matches_only_the_preview():
    raw = example()
    raw["tool_calls"][1]["result"]["data"] = "inconsistent"
    assert _evidence(_review(raw, 1)[1]) == {2: (True, "none")}


@pytest.mark.parametrize("together", [True, False])
def test_shared_address_and_port_replies_never_combine_to_complete_a_joint_target(together):
    requests = [query(IP, err=BAD_IP), query(BOTH, err=BAD_IP), query(REQUIRED, err=ITERATE)]
    addresses, ports = query(ADDRESS, OK), query(FINAL, PORTS)
    batches = ([addresses, ports],) if together else ([addresses], [ports])
    rows = _review(_raw(requests, *batches), 1, 2, 3)
    assert _evidence(rows[1]) == {4: (True, "endpoint_fields")}
    assert _evidence(rows[2]) == {4: (False, "endpoint_partial"), 5: (False, "endpoint_partial")}
    assert _evidence(rows[3]) == {5: (False, "endpoint_fields")}


def test_one_joint_reply_can_cover_two_endpoints_without_using_either_preview():
    raw = _raw([query(IP, err=BAD_IP), query(REQUIRED, err=ITERATE)], [query(_DUAL, _DATA)])
    rows = _review(raw, 1, 2)
    assert _evidence(rows[1]) == _evidence(rows[2]) == {3: (False, "endpoint_fields")}


def test_parameter_match_is_independent_of_returning_all_requested_fields():
    failed = _DUAL.replace(".addresses[]?", ".addresses[]?.ip")
    partial = [{"hosts": [PRIVATE], "sockets": []}]
    raw = _raw([query(failed, err=BAD_IP)], [query(_DUAL, partial)], [query(_DUAL + " ", _DATA)])
    assert _evidence(_review(raw, 1)[1]) == {2: (True, "endpoint_partial"), 3: (False, "endpoint_fields")}


@pytest.mark.parametrize("case", _CASES[:2], ids=["service", "slice"])
def test_dropping_a_column_and_returning_the_preview_are_different_evidence(case):
    kind, columns, error, _, _, repaired, reduced = case
    raw = _raw(
        [_table(kind, columns, error=error)], [_table(kind, reduced, count=1), _table(kind, repaired, count=2)]
    )
    row = _review(raw, 1)[1]
    assert row["code"] == "columns"
    # The kubectl comparison still matches, but the label was not offered for dispatch.
    assert _evidence(row) == {2: (False, "columns_dropped"), 3: (kind == "services", "columns_repaired")}


def test_a_matching_projection_on_an_empty_table_never_claims_target_values():
    kind, columns, error, _, _, repaired, _ = _CASES[0]
    raw = _raw([_table(kind, columns, error=error)], [_table(kind, repaired)])
    assert _evidence(_review(raw, 1)[1]) == {2: (True, "none")}


def test_a_generic_diagnostic_has_no_deducible_target():
    raw = _raw(
        [
            generic(),
            generic(".metadata.name", SELECTOR, field_selector="private-filter=="),
            entry(expr=_BAD_EXPR, error=COMPILE),
        ]
    )
    rows = _review(raw, 1, 2, 3, state="unsupported")
    assert {r["code"] for r in rows.values()} == {"columns", "selector", "jq_syntax"}
    assert all(not row["later"] for row in rows.values())


@pytest.mark.parametrize("text", ['{"root_causes":[', '{"root_causes":[]} trailing'])
def test_bad_report_preserves_visible_preview_matching_without_certifying_the_followup(text):
    raw = _raw([query(IP, err=BAD_IP)], [query(ADDRESS, OK)])
    raw["result"] = raw["messages"][-1]["content"] = text
    row = _review(raw, 1, state="unavailable")[1]
    assert _evidence(row) == {2: (True, "none")}


def test_substituting_the_first_image_cannot_recover_an_unknown_second_container():
    kind, columns, error, _, _, _, reduced = _CASES[3]
    substitute = columns.replace("containers[1]", "containers[0]")
    raw = _raw(
        [_table(kind, columns, error=error)],
        [_table(kind, substitute, count=1), _table(kind, reduced, count=1)],
    )
    row = _review(raw, 1)[1]
    assert row["action"] == "manual"
    assert _evidence(row) == {3: (False, "columns_dropped")}


def test_only_same_scope_table_controls_can_be_shared_by_parallel_hints():
    kind, columns, error, _, _, repaired, reduced = _CASES[0]
    failed = _table(kind, columns, error=error, label="app=private-filter")
    raw = _raw(
        [failed, deepcopy(failed)],
        [_table(kind, repaired, count=1), _table(kind, reduced, count=1)],
        [_table(kind, repaired, count=1, label="app=private-filter")],
    )
    rows = _review(raw, 1, 2)
    for row in rows.values():
        # The original suggestion remains a preview even after a matching page arrives.
        assert row["action"] == "preview"
        assert _evidence(row) == {5: (True, "columns_repaired")}
