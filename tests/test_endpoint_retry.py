"""Synthetic API responses for prefix-only projection checks. No historical input or real jq."""

import json
from copy import deepcopy

import pytest
from test_endpoint_query import (
    ADDRESS,
    ARRAY,
    BAD_IP,
    EMPTY,
    IP,
    OK,
    RAW,
    REQUIRED,
    history,
    query,
)
from test_endpoint_retry_visibility import _messages
from test_query_comparison import ITERATE
from test_query_visibility import PRIVATE
from test_trajectory_cost import SECRET

from scripts import endpoint_retry_review as experiment
from triage import endpoint_query

BOTH = ".items[]|{members:[.endpoints[]|{a:[.addresses[].ip],p:.ports}]}"
PARTIAL = BOTH.replace(".ip", "").replace("p:.ports", "p:[.ports[]|.port]")
GUARDED = PARTIAL.replace(".endpoints[]", "(.endpoints // [])[]").replace("[.addresses[]]", ".addresses")
FINAL = ".items[]|{name:.metadata.name,n:(.endpoints|tostring|length),p:.ports}"
PORTS = [{"name": PRIVATE, "n": 107, "p": [{"port": 8080}]}]


def _record(*turns):
    raw = history(*turns)
    raw["messages"], _ = _messages(*turns)
    return raw


def _review(*steps):
    raw = _record(*([s] for s in steps))
    before = deepcopy(raw)
    item = experiment.audit(raw)
    assert before == raw
    public = json.dumps(item, ensure_ascii=False)
    for secret in (PRIVATE, SECRET, ".items", "metadata", "jq_expr", "Cannot iterate", "8080", "tool_call_id"):
        assert secret not in public
    return item


def test_partial_fix_repeated_error_and_change_of_projection_are_three_distinct_steps():
    item = _review(
        query(BOTH, err=BAD_IP),
        query(GUARDED, err=ITERATE),
        query(GUARDED, err=ITERATE),
        query(FINAL, PORTS),
    )
    first, second, third, fourth = item["dispatch"]
    assert first["risks"] == ["address_index", "port_missing"]
    assert first["relation"] == "first"
    assert second["changed"] == ["address", "ports"] and not second["repeated"]
    assert second["address"] == "strings" and second["ports"] == "nested_required"
    assert third["repeated"] == ["port_iteration"] and third["previous_errors"] == [2]
    assert third["controls"] == [2] and third["prior"] == [1, 2] and not third["changed"]
    assert fourth["changed"] == ["ports"] and fourth["dropped"] == ["address"]
    assert fourth["length_unit"] == "characters" and fourth["ports"] == "slice"
    assert not fourth["risks"] and fourth["controls"] == [3]
    a, b, c, d = item["observations"]
    assert a["issue"] == "address_index" and b["issue"] == c["issue"] == "port_iteration"
    assert d == {
        "call": 4,
        "visible_from": 5,
        "category": "nonempty",
        "slices_with_ports": 1,
        "serialized_lengths": 1,
    }
    assert item["counts"]["dispatch_warnings"] == item["counts"]["matching_issues"] == 2
    assert item["counts"]["repeat_warnings"] == item["counts"]["repeated_issues"] == 1
    assert item["counts"]["warned_tokens_once"] == 22
    assert item["counts"]["warned_exposure"] == 55
    # The new analysis must not broaden accepted inputs to the existing editor.
    with pytest.raises(ValueError):
        endpoint_query._projection(FINAL)


@pytest.mark.parametrize(
    "before,after,relation",
    [
        ('.metadata.name=="one"', '.metadata.name=="two"', "different_filter"),
        ('.metadata.name=="a b"', '.metadata.name=="ab"', "different_filter"),
        ('.metadata.name=="a b"', '.metadata.name == "a b"', "same_filter"),
        ('.metadata.name=="{x}"', '.metadata.name=="{x}"', "same_filter"),
        ('.metadata.name=="a"', r'.metadata.name=="\u0061"', "same_filter"),
        ('.metadata.labels["x"]=="v"', '.metadata.labels["y"]=="v"', "different_filter"),
        ('.metadata.labels["x"]|test("one")', '.metadata.labels["x"]|test("two")', "different_filter"),
        ('.metadata.name=="a"', '.metadata.name|contains("a")', "unknown_filter"),
    ],
)
def test_keep_literals_and_decline_unknown_predicates(before, after, relation):
    def filtered(condition):
        return query(IP.replace("|", "| select(" + condition + ") |"), err=BAD_IP)

    item = _review(filtered(before), filtered(after))
    retry = item["dispatch"][1]
    assert retry["relation"] == relation
    assert bool(retry["repeated"]) == (relation == "same_filter")


@pytest.mark.parametrize("field", ["namespace", "field_selector", "label_selector"])
def test_changed_resource_scope_not_counted_as_a_retry(field):
    first, second = query(IP, err=BAD_IP), query(IP, err=BAD_IP)
    # Change the actual request. Keep the reply out of this comparison.
    second["result"]["params"][field] = PRIVATE
    item = _review(first, second)
    assert item["dispatch"][1]["relation"] == "different_scope"
    assert not item["dispatch"][1]["repeated"]


def test_core_endpoints_or_wrong_api_cannot_authorize_a_destructive_address_fix():
    item = _review(
        query(IP, err=BAD_IP, kind="endpoints", version="v1"),
        query(IP, err=BAD_IP, version="v1"),
        query(IP, err=BAD_IP),
    )
    assert len(item["dispatch"]) == 2 and item["counts"]["jq_requests"] == 3
    assert item["observations"][0]["category"] == "unverified"
    assert item["dispatch"][1]["relation"] == "first"


@pytest.mark.parametrize(
    "expr,rows,mode,issue",
    [
        (RAW, EMPTY, "nested_plain", "port_missing"),
        (ARRAY, [{"e": [{"p": []}]}], "nested_optional", "port_missing"),
        (ADDRESS, OK, "not_read", "ready_label"),
        (".items[]|{summary:(.endpoints|length)}", [{"summary": 2}], "not_read", None),
    ],
)
def test_nonempty_is_not_a_port_repair(expr, rows, mode, issue):
    item = _review(query(REQUIRED, err=ITERATE), query(expr, rows))
    step, observed = item["dispatch"][-1], item["observations"][-1]
    assert step["ports"] == mode and not step["repeated"]
    assert ("ports" in step["dropped"]) == (mode == "not_read")
    assert observed.get("issue") == issue and "slices_with_ports" not in observed
    assert "serialized_lengths" not in observed
    if expr == ADDRESS:
        assert observed["addresses"] == 1 and step["ready_label"]


def test_multiple_prior_errors_tie_and_one_dispatch_counts_once():
    raw = _record(
        [query(IP, err=BAD_IP), query(REQUIRED, err=ITERATE)],
        [query(PARTIAL.replace(".addresses[]", ".addresses[].ip"), err=BAD_IP)],
    )
    item = experiment.audit(raw)
    step = item["dispatch"][-1]
    assert step["controls"] == step["previous_errors"] == [1, 2]
    assert step["repeated"] == ["address_index", "port_iteration"]
    assert not step["changed"]
    assert item["counts"]["warned_tokens_once"] == 11
    assert item["counts"]["warned_exposure"] == 11
    assert item["counts"]["repeat_warnings"] == 1


def test_repeated_access_may_not_execute_and_does_not_imply_another_exception():
    filtered = IP.replace("|", '|select(.metadata.name=="edge-a")|')
    item = _review(query(filtered, err=BAD_IP), query(filtered))
    assert item["counts"]["repeat_warnings"] == 1 and item["counts"].get("repeated_issues", 0) == 0
    assert item["observations"][-1]["issue"] == "untested_address"
    assert item["same_filter_checks"][0]["matched"] is False


def test_late_unsupported_reply_can_only_change_the_outcome():
    raw = _record([query(IP, err=BAD_IP)], [query(IP, err=BAD_IP)])
    baseline = experiment.audit(raw)
    raw["messages"][-2]["content"] = "unverified"
    raw["tool_calls"][1]["result"]["status"] = "error"
    changed = experiment.audit(raw)
    assert baseline["dispatch"] == changed["dispatch"]
    assert changed["observations"][-1]["category"] == "unverified"
    assert changed["counts"]["repeat_warnings"] == 1
    assert not changed["same_filter_checks"][0]["matched"]


@pytest.mark.parametrize("field,bad", [("n", True), ("n", -1), ("n", "34"), ("p", [{"port": True}]), ("p", [])])
def test_port_and_character_evidence_have_separate_type_checks(field, bad):
    row = {**PORTS[0], field: bad}
    observed = _review(query(FINAL, [row]))["observations"][0]
    assert ("serialized_lengths" in observed) == (field == "p")
    assert ("slices_with_ports" in observed) == (field == "n")


def test_literal_terminal_overlap_is_private_and_never_changes_the_dispatch():
    raw = _record([query(FINAL, PORTS)])
    item = experiment.audit(raw)
    raw["result"] = raw["messages"][-1]["content"] = json.dumps(
        {"root_causes": [], "explanation": "107 " + PRIVATE}
    )
    changed = experiment.audit(raw)
    assert changed["dispatch"] == item["dispatch"]
    assert changed["observations"] == item["observations"]
    assert changed["terminal_overlap"]["numeric_overlaps"] == 1
    assert item["terminal_overlap"]["numeric_overlaps"] == 0
    assert PRIVATE not in json.dumps(changed["terminal_overlap"])


def test_cli_never_executes_expressions_or_overwrites_a_previous_result(tmp_path, monkeypatch):
    import subprocess

    def forbidden(*args, **kwargs):
        raise AssertionError("no execution")

    monkeypatch.setattr(subprocess, "run", forbidden)
    raw = _record([query(IP, err=BAD_IP)], [query(ADDRESS, OK)])
    src = tmp_path / "FL02-r1.json"
    src.write_text(json.dumps(raw), encoding="utf8")
    monkeypatch.setattr(experiment.trajectory_cost, "sources", lambda _: [src])
    out = tmp_path / "out.json"
    args = ["--out", str(out)]
    assert experiment.main(args) == 0
    data = out.read_bytes()
    assert json.loads(data)["counts"]["same_filter"] == 1
    assert all(s.encode() not in data for s in (PRIVATE, SECRET, ".items", "tool_call_id", "stderr", "jq_expr"))
    with pytest.raises(SystemExit):
        experiment.main(args)
    assert out.read_bytes() == data
    raw["num_compactions"] = 1
    src.write_text(json.dumps(raw), encoding="utf8")
    target = tmp_path / "unsafe.json"
    with pytest.raises(SystemExit):
        experiment.main(["--out", str(target)])
    assert not target.exists()


@pytest.mark.parametrize(
    "unguarded,possible",
    [
        (PARTIAL, ["endpoints", "addresses", "nested_ports"]),
        (PARTIAL.replace(".endpoints[]", ".endpoints[]?"), ["addresses", "nested_ports"]),
        (PARTIAL.replace("[.addresses[]]", ".addresses"), ["endpoints", "nested_ports"]),
        (PARTIAL.replace("[.addresses[]]", "[.addresses[]?]"), ["endpoints", "nested_ports"]),
    ],
)
def test_same_error_text_only_proves_recurrence_after_ruling_out_other_required_traversals(unguarded, possible):
    item = _review(
        query(BOTH, err=BAD_IP),
        query(unguarded, err=ITERATE),
        query(GUARDED, err=ITERATE),
        query(GUARDED, err=ITERATE),
    )
    _, unclear, direct, repeat = item["observations"]
    assert unclear["possible_sources"] == possible
    assert unclear["risk_only"] == "port_iteration" and "issue" not in unclear
    assert direct["issue"] == repeat["issue"] == "port_iteration"
    _, _, earlier, later = item["dispatch"]
    assert earlier["ambiguous_prior"] == [2]
    assert earlier["risks"] == ["port_iteration"] and not earlier["repeated"]
    assert later["previous_errors"] == [3] and later["repeated"] == ["port_iteration"]
    assert item["counts"]["ambiguous_issues"] == 1
    assert item["counts"]["repeated_issues"] == 1
    assert item["counts"]["matching_issues"] == 2


def test_two_ambiguous_replies_cannot_confirm_one_another():
    item = _review(query(PARTIAL, err=ITERATE), query(PARTIAL, err=ITERATE))
    step = item["dispatch"][-1]
    assert step["risks"] and step["ambiguous_prior"] == [1]
    assert not step["repeated"] and not step["previous_errors"]
    assert item["same_filter_checks"][0]["ambiguous"]
    assert not item["same_filter_checks"][0]["matched"]
