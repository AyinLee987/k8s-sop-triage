"""Only later, fully linked EndpointSlice replies can support a localized tool follow-up."""

import json
from copy import deepcopy

import pytest
from test_endpoint_query import ADDRESS, BAD_IP, IP, OK, REQUIRED, query
from test_endpoint_retry import BOTH, FINAL, PARTIAL, PORTS
from test_query_comparison import ITERATE
from test_query_visibility import PRIVATE
from test_tool_localization_query import _raw
from test_trajectory_cost import SECRET

_DUAL = ".items[] | {hosts: [.endpoints[]?.addresses[]?], sockets: [.ports[]? | {number: .port}]}"
_DATA = [{"hosts": [PRIVATE], "sockets": [{"number": 8080}]}]
_ALIAS = ADDRESS.replace("ready", "hosts")
_HOSTS = [{"hosts": [PRIVATE]}]


def _audit(raw):
    from triage.tool_followup import audit

    original = deepcopy(raw)
    report = audit(raw)
    assert raw == original
    assert report["state"] == "ready"
    text = json.dumps(report, allow_nan=False)
    for private in (PRIVATE, SECRET, ".items", "tool_call_id", "jq_expr", "boutique", "8080", "Cannot index"):
        assert private not in text
    return report["rows"]


def _unseen(raw):
    (row,) = _audit(raw)
    assert row["status"] == "unseen" and row["followups"] == []


@pytest.mark.parametrize(
    "expr,rows,exact",
    [
        (ADDRESS, OK, True),
        (ADDRESS + " ", OK, False),
        (_ALIAS, _HOSTS, False),
        ("[" + _ALIAS + "]", [_HOSTS], False),
        (_DUAL, _DATA, False),
    ],
)
def test_only_the_original_projection_edit_is_exact(expr, rows, exact):
    (hit,) = _audit(_raw([query(IP, err=BAD_IP)], [query(expr, rows)]))
    assert (hit["call"], hit["turn"], hit["visible_from"], hit["code"]) == (1, 1, 2, "jq_index")
    assert hit["targets"] == ["addresses"]
    assert hit["status"] == ("exact" if exact else "fields")
    (retry,) = hit["followups"]
    assert (retry["call"], retry["turn"], retry["visible_from"]) == (2, 2, 3)
    assert retry["fields"] == ["addresses"] and retry["exact"] is exact


@pytest.mark.parametrize("complete", [False, True])
def test_an_exact_request_with_missing_slice_ports_cannot_upgrade_a_different_reply(complete):
    original = _DUAL.replace(".addresses[]?", ".addresses[]?.ip")
    turns = [[query(original, err=BAD_IP)], [query(_DUAL, [{"hosts": [PRIVATE], "sockets": []}])]]
    if complete:
        turns.append([query(_DUAL + " ", _DATA)])
    (hit,) = _audit(_raw(*turns))
    assert hit["status"] == ("fields" if complete else "partial")
    by_call = {row["call"]: row for row in hit["followups"]}
    assert by_call[2]["exact"] is True and by_call[2]["fields"] == ["addresses"]
    if complete:
        assert by_call[3]["exact"] is False and set(by_call[3]["fields"]) == {"addresses", "ports"}


def test_each_failure_keeps_its_own_target_when_the_same_reply_supports_both():
    raw = _raw([query(IP, err=BAD_IP), query(REQUIRED, err=ITERATE)], [query(_DUAL, _DATA)])
    rows = {row["call"]: row for row in _audit(raw)}
    assert rows.keys() == {1, 2}
    for call, code, target in [(1, "jq_index", "addresses"), (2, "jq_iterate", "ports")]:
        hit = rows[call]
        assert hit["code"] == code and hit["targets"] == [target] and hit["status"] == "fields"
        (later,) = hit["followups"]
        assert later["call"] == 3 and later["fields"] == [target] and later["exact"] is False


@pytest.mark.parametrize("concurrent", [True, False])
def test_separate_replies_cannot_be_combined_to_claim_both_targets(concurrent):
    addresses, ports = query(ADDRESS, OK), query(FINAL, PORTS)
    turns = ([addresses, ports],) if concurrent else ([addresses], [ports])
    (hit,) = _audit(_raw([query(BOTH, err=BAD_IP)], *turns))
    assert set(hit["targets"]) == {"addresses", "ports"}
    assert hit["status"] == "partial"
    assert {r["call"]: r["fields"] for r in hit["followups"]} == {2: ["addresses"], 3: ["ports"]}
    assert all(r["exact"] is False for r in hit["followups"])


def test_one_later_reply_can_supply_both_fields_without_resolving_the_original_null_source():
    raw = _raw([query(PARTIAL, err=ITERATE)], [query(_ALIAS, _HOSTS)], [query(_DUAL, _DATA)])
    (hit,) = _audit(raw)
    assert hit["code"] == "jq_iterate" and hit["status"] == "fields"
    assert set(hit["targets"]) == {"addresses", "ports"}
    assert set(hit["possible_sources"]) == {"endpoints", "addresses", "nested_ports"}
    evidence = {r["call"]: set(r["fields"]) for r in hit["followups"]}
    assert evidence == {2: {"addresses"}, 3: {"addresses", "ports"}}


def test_simultaneously_requested_projection_is_not_a_followup():
    _unseen(_raw([query(IP, err=BAD_IP), query(ADDRESS, OK)]))


def test_delayed_error_excludes_an_earlier_dispatch_even_when_its_result_arrives_after_the_error():
    raw = _raw([query(IP, err=BAD_IP)], [query(ADDRESS, OK)], [query(_ALIAS, _HOSTS)])
    raw["messages"][3], raw["messages"][4] = raw["messages"][4], raw["messages"][3]
    raw["tool_calls"].reverse()
    (hit,) = _audit(raw)
    assert (hit["call"], hit["turn"], hit["visible_from"]) == (3, 1, 3)
    assert hit["status"] == "fields"
    (followup,) = hit["followups"]
    assert (followup["call"], followup["turn"], followup["visible_from"]) == (1, 3, 4)


def test_a_same_filter_decision_must_include_this_specific_error_in_its_prior():
    other = IP.replace("|", '| select(.metadata.name=="other") |')
    _unseen(_raw([query(ADDRESS, OK)], [query(other, err=BAD_IP)], [query(ADDRESS, OK)]))


@pytest.mark.parametrize("field", ["namespace", "field_selector", "label_selector"])
def test_matching_echo_and_response_cannot_bridge_a_scope_change(field):
    later = query(ADDRESS, OK)
    saved = later["result"]
    saved["params"][field] = PRIVATE
    payload = json.loads(saved["data"])
    payload["scope"][field] = PRIVATE
    saved["data"] = json.dumps(payload)
    _unseen(_raw([query(IP, err=BAD_IP)], [later]))


@pytest.mark.parametrize(
    "later",
    [
        query(ADDRESS, OK, kind="endpoints", version="v1"),
        query(ADDRESS, OK, version="v1"),
        query(ADDRESS, OK, notes=["partial"]),
        query(ADDRESS),
        query(ADDRESS, [{"ready": []}]),
        query(ADDRESS, [{"ready": [True]}]),
        query(_ALIAS, OK),
        query(ADDRESS.replace("|", '| select(.metadata.name=="other") |'), OK),
        query(FINAL, PORTS),
    ],
)
def test_even_an_apparent_success_requires_the_same_scope_and_observed_target(later):
    _unseen(_raw([query(IP, err=BAD_IP)], [later]))


@pytest.mark.parametrize("port", [True, 0, "8080", 65536, None])
def test_an_alias_does_not_turn_an_invalid_port_into_number_evidence(port):
    later = query(_DUAL, [{"hosts": [PRIVATE], "sockets": [{"number": port}]}])
    _unseen(_raw([query(REQUIRED, err=ITERATE)], [later]))


@pytest.mark.parametrize(
    "damage",
    ["saved_params", "wrong_echo", "wrong_id", "no_echo", "missing_name", "altered_body", "trailing_blank"],
)
def test_partial_or_inconsistent_envelopes_cannot_confirm_a_followup(damage):
    raw = _raw([query(IP, err=BAD_IP)], [query(ADDRESS, OK)])
    reply = raw["messages"][5]
    saved = raw["tool_calls"][1]["result"]
    if damage == "saved_params":
        saved["params"]["jq_expr"] = IP
    elif damage == "wrong_echo":
        reply["content"] = reply["content"].replace(ADDRESS, IP, 1)
    elif damage == "wrong_id":
        reply["content"] = reply["content"].replace(reply["tool_call_id"], "other", 1)
    elif damage == "no_echo":
        reply["content"] = reply["content"].split("\n", 1)[1]
    elif damage == "missing_name":
        del reply["name"]
    elif damage == "altered_body":
        saved["data"] = saved["data"].replace(PRIVATE, "private-alternative")
    else:
        reply["content"] += " "
    _unseen(raw)


@pytest.mark.parametrize("layer", ["result", "call", "message"])
@pytest.mark.parametrize(
    "patch", [{"images": [PRIVATE]}, {"error": PRIVATE}, {"status": "error"}, {"return_code": 1}]
)
def test_transport_errors_or_images_block_otherwise_exact_evidence(layer, patch):
    raw = _raw([query(IP, err=BAD_IP)], [query(ADDRESS, OK)])
    call = raw["tool_calls"][1]
    {"call": call, "result": call["result"], "message": raw["messages"][5]}[layer].update(patch)
    _unseen(raw)
