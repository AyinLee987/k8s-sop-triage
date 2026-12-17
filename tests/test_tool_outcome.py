"""Factual follow-up comparisons on ordinary completed runs. Never synthesize feedback metadata."""

import json
from copy import deepcopy

import pytest
from test_coach_experiment import KEY, MODE, tagged
from test_endpoint_query import ADDRESS, BAD_IP, IP, OK, REQUIRED, query
from test_endpoint_retry import FINAL, PORTS
from test_log_arguments import FIXED
from test_log_stages import page
from test_query_arguments_history import _control, _history
from test_query_comparison import ITERATE, SELECTOR
from test_query_visibility import PRIVATE
from test_table_columns import _CASES, _REPAIRED, _service, _table
from test_tool_followup_endpoint import _DATA, _DUAL
from test_tool_followup_log import example
from test_tool_followup_receipts import _case, _damage
from test_tool_localization_query import _raw

from triage import tool_outcome as outcome


def _review(raw):
    before = deepcopy(raw)
    view = outcome.review(raw)
    assert before == raw
    assert view and view["version"] == 1
    text = json.dumps(view, ensure_ascii=False, allow_nan=False)
    for token in (
        PRIVATE,
        "private",
        ".addresses",
        ".metadata",
        "tool_call",
        "boutique",
        "filter=",
        "shippingservice",
        "jq_expr",
        "8080",
    ):
        assert token not in text
    for row in view["rows"]:
        assert row["turn"] < row["visible_from"]
        assert len(row["links"]) == len({r["issued"] for r in row["links"]})
        for item in row["links"]:
            assert row["issued"] < item["issued"]
            assert row["visible_from"] <= item["turn"] < item["visible_from"]
    return view


@pytest.mark.parametrize(
    "tool,evidence", [("logs", "log_page"), ("endpoint", "endpoint_fields"), ("table", "columns_repaired")]
)
def test_exact_request_and_bound_nonempty_reply_are_distinct(tool, evidence):
    raw = _case(tool)
    view = _review(raw)
    (row,) = view["rows"]
    (link,) = row["links"]
    assert link["same_preview"] and link["evidence"] == evidence and link["reply"] == "nonempty"
    assert view["later_calls"] == 1 and view["shared_calls"] == []
    assert _review(raw | {"auto_correct": False, "verdict": "private", "score": 0}) == view


@pytest.mark.parametrize("tool", ["logs", "endpoint", "table"])
@pytest.mark.parametrize(
    "conflict",
    ["result.tool_call_id", "function.params", "reply.data", "result.data", "client.role", "result.name"],
)
def test_archive_conflict_cannot_certify_a_later_success(tool, conflict):
    raw = _case(tool)
    _damage(raw, 2, conflict)
    (row,) = _review(raw)["rows"]
    (link,) = row["links"]
    assert link["same_preview"] and link["reply"] == "unverified" and link["evidence"] == "none"


def test_a_repeated_error_and_one_empty_table_count_as_two_distinct_later_calls():
    raw = _raw([_service()], [_service()], [_table("services", _REPAIRED, count=0)])
    raw["tool_calls"].reverse()
    view = _review(raw)
    assert view["later_calls"] == 2 and view["shared_calls"] == [1]
    first, second = view["rows"]
    repeat, empty = first["links"]
    assert repeat["repeat"] and repeat["same_error"] and not repeat["same_preview"]
    assert (repeat["turn"], repeat["call"]) == (2, 2)
    assert second["links"] == [empty] and empty["call"] == 1 and empty["issued"] == 3
    assert empty["reply"] == "empty" and empty["same_preview"] and empty["evidence"] == "none"


def test_prior_or_concurrent_request_does_not_become_a_later_request_via_late_delivery():
    raw = _raw([query(IP, err=BAD_IP)], [query(ADDRESS, OK)], [query(ADDRESS + " ", OK)])
    messages = raw["messages"]
    messages[3], messages[4] = messages[4], messages[3]
    raw["tool_calls"].reverse()
    (row,) = _review(raw)["rows"]
    (link,) = row["links"]
    assert row["visible_from"] == 3
    assert (link["call"], link["issued"], link["turn"]) == (1, 3, 3)
    assert link["evidence"] == "endpoint_fields" and not link["same_preview"]
    (row,) = _review(_raw([query(IP, err=BAD_IP), query(ADDRESS, OK)]))["rows"]
    assert not row["links"]


def test_parameter_match_does_not_supply_missing_fields_or_merge_snapshots():
    original = _DUAL.replace(".addresses[]?", ".addresses[]?.ip")
    raw = _raw(
        [query(original, err=BAD_IP)],
        [query(_DUAL, [{"hosts": [PRIVATE], "sockets": []}])],
        [query(FINAL, PORTS)],
    )
    (row,) = _review(raw)["rows"]
    address, port = row["links"]
    assert address["same_preview"] and address["reply"] == "nonempty"
    assert not port["same_preview"]
    assert address["fields"] == port["missing"] == ["addresses"]
    assert port["fields"] == address["missing"] == ["ports"]
    assert address["evidence"] == port["evidence"] == "endpoint_partial"


def test_same_page_can_support_different_fields_for_different_sources():
    raw = _raw([query(IP, err=BAD_IP), query(REQUIRED, err=ITERATE)], [query(_DUAL, _DATA)])
    view = _review(raw)
    assert view["shared_calls"] == [3] and view["later_calls"] == 1
    assert [r["links"][0]["fields"] for r in view["rows"]] == [["addresses"], ["ports"]]


def test_changed_log_request_does_not_reveal_filter_values_or_override_exact_retrieval():
    raw = example({}, {"limit": 70}) | {"prompt_version": "v4"}
    (row,) = _review(raw)["rows"]
    exact, altered = row["links"]
    assert exact["same_preview"] and exact["evidence"] == "log_page"
    assert not altered["same_preview"] and altered["changed"] == ["limit"]
    assert altered["evidence"] == "log_changed"


@pytest.mark.parametrize("kind", ["table", "jq"])
def test_comparison_key_survives_preview_suppression_for_a_prior_request(kind):
    raw = _history([_control(kind)], [kind], [_control(kind)])
    (row,) = _review(raw)["rows"]
    (link,) = row["links"]
    assert row["code"] == "query_unquoted" and link["issued"] == 3
    assert link["same_preview"] and link["evidence"] == "query_exact"
    assert link["reply"] == link["query_result"] == "empty"


@pytest.mark.parametrize(
    "bad",
    [
        {"num_compactions": 1},
        {"num_llm_calls": False},
        {"record_only": True},
        {"finish_reason": "length"},
        {"error": "private"},
    ],
)
def test_refuse_incomplete_or_ineligible_runs(bad):
    assert outcome.review(_case("table") | bad) is None
    assert outcome.review(tagged() | {KEY: MODE}) is None


@pytest.mark.parametrize("tool", ["table", "endpoint", "logs", "jq"])
def test_archive_no_data_cannot_certify_nonempty_visible_results(tool):
    raw = _case(tool) if tool != "jq" else _history(["jq"], [_control("jq", rows=1)])
    raw["tool_calls"][1]["result"]["status"] = "no_data"
    (row,) = _review(raw)["rows"]
    (link,) = row["links"]
    assert link["same_preview"] and link["evidence"] == "none" and link["reply"] == "unverified"


@pytest.mark.parametrize("status,expected", [("no_data", "empty"), ("success", None)])
def test_an_empty_log_receipt_uses_its_own_status_convention(status, expected):
    raw = _case("logs")
    _, text = page(1, 0, 0, **FIXED)
    saved = raw["tool_calls"][1]["result"]
    reply = raw["messages"][3]
    reply["content"] = reply["content"].replace(saved["data"], text)
    saved.update(status=status, data=text)
    if expected is None:
        # A declared successful log page with an empty-result footer fails the upstream run check.
        assert outcome.review(raw) is None
        return
    (row,) = _review(raw)["rows"]
    (link,) = row["links"]
    assert link["same_preview"] and link["reply"] == expected and link["evidence"] == "none"


@pytest.mark.parametrize("role", ["user", "system"])
def test_a_reply_outside_the_last_batch_cannot_inflate_shared_call_totals(role):
    raw = _raw([_service()], [_service()], [_table("services", _REPAIRED, count=1)])
    raw["messages"].insert(4, {"role": role, "content": "synthetic"})
    view = _review(raw)
    (row,) = view["rows"]
    assert row["call"] == 2 and view["later_calls"] == 1 and not view["shared_calls"]


@pytest.mark.parametrize("category", ["empty", "nonempty", "diagnostic", "unverified"])
def test_repeated_parameters_do_not_assume_a_repeated_error_or_recovery(category):
    kind, columns, error, *_ = _CASES[2]
    first = _table(kind, columns, error=error)
    other = _table(
        kind, columns, count=int(category == "nonempty"), error=SELECTOR if category == "diagnostic" else None
    )
    raw = _raw([first], [other])
    if category == "unverified":
        _damage(raw, 2, "result.tool_call_id")
    (link,) = _review(raw)["rows"][0]["links"]
    assert link["repeat"] and not link["same_error"] and link["reply"] == category


def test_different_filter_can_still_recur_without_repeating_the_same_request():
    raw = _raw([_service()], [_service(pattern="private-pattern")], [_service(pattern="private-pattern")])
    view = _review(raw)
    first, changed, exact = view["rows"]
    assert "recurrence" not in first and not first["links"]
    assert changed["recurrence"] == {"source": 1, "target": "same", "exact": False, "depth": 2}
    assert exact["recurrence"] == {"source": 2, "target": "same", "exact": True, "depth": 3}
    (link,) = changed["links"]
    assert link["same_error"] and link["reply"] == "diagnostic"


@pytest.mark.parametrize("reverse", [True, False])
def test_parallel_errors_are_not_a_sequence_and_prior_ties_use_issue_order(reverse):
    raw = _raw([_service(), _service(pattern="private-pattern")], [_service()])
    if reverse:
        raw["tool_calls"].reverse()
    a, b, c = _review(raw)["rows"]
    assert not any("recurrence" in r for r in (a, b))
    assert c["recurrence"]["source"] == b["call"] and not c["recurrence"]["exact"]
    assert a["links"][0]["same_error"] and not b["links"]
    assert a["links"][0]["call"] == c["call"]
