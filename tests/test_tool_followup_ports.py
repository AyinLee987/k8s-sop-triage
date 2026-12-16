"""Synthetic responses to the port-binding queries proposed by the local rewriter."""

import json

import pytest
from test_endpoint_query import BAD_IP, ITERATE, REQUIRED, query
from test_endpoint_retry import BOTH, PARTIAL
from test_tool_followup_endpoint import _audit, _unseen
from test_tool_localization_query import _raw

from scripts import endpoint_repair_controls as controls
from triage import endpoint_repair, trajectory


def _proposal(expr=REQUIRED, error=ITERATE):
    failed = query(expr, err=error)
    raw = _raw([failed])
    [plan] = endpoint_repair.proposals(raw, trajectory.review(raw))
    assert plan.summary["action"] == "draft" and "slice_ports" in plan.summary["edits"]
    assert "$slice.ports" in plan.params["jq_expr"]
    return failed, plan.params["jq_expr"]


def _response(expr, rows, *, total=None, **options):
    """A wrapped jq stream has one result, even when it projects multiple slices."""
    item = query(expr, rows, **options)
    saved = item["result"]
    data = json.loads(saved["data"])
    data["total_items_processed"] = len(rows) if total is None else total
    saved["data"] = json.dumps(data)
    return item


def _ports(*values):
    return {"e": [{"p": value} for value in values]}


def _exact(raw, *, joint=False):
    [hit] = _audit(raw)
    assert hit["code"] == ("jq_index" if joint else "jq_iterate")
    assert hit["status"] == "exact"
    fields = ["addresses", "ports"] if joint else ["ports"]
    assert hit["targets"] == fields
    [later] = hit["followups"]
    assert later["fields"] == fields and later["exact"] is True
    assert (later["turn"], later["visible_from"]) == (2, 3)
    return hit, later


@pytest.mark.parametrize("wrap", [False, True])
@pytest.mark.parametrize("reverse", [False, True])
def test_exact_number_projection_compares_members_only_inside_their_own_slice(wrap, reverse):
    failed, edit = _proposal("[" + REQUIRED + "]" if wrap else REQUIRED)
    rows = [_ports([8080, 9090], [8080, 9090]), _ports([8443])]
    if reverse:
        rows.reverse()
    raw = _raw([failed], [_response(edit, [rows] if wrap else rows, total=len(rows))])
    if reverse:
        raw["tool_calls"].reverse()
    hit, later = _exact(raw)
    assert (hit["call"], later["call"]) == ((2, 1) if reverse else (1, 2))


@pytest.mark.parametrize(
    "value", [None, [], [None], [False], [0], [-1], [65536], [80.0], ["80"], [{"port": 80}]]
)
def test_no_credit_for_missing_or_non_numeric_projected_ports(value):
    failed, edit = _proposal()
    _unseen(_raw([failed], [_response(edit, [_ports(value)])]))


@pytest.mark.parametrize(
    "rows",
    [
        [],
        [{"e": []}],
        [{"e": {"p": [8080]}}],
        [{"e": [{"ports": [8080]}]}],
        [{"e": [{"p": [8080], "extra": None}]}],
        [{"e": [{"p": [8080]}], "extra": []}],
        [_ports([8080]), _ports([])],
        [_ports([8080], [9090])],
        [_ports([8080, 9090], [9090, 8080])],
        [_ports([8080]), _ports([1], [True])],
    ],
)
def test_empty_wrong_shape_and_conflicting_copies_are_not_port_evidence(rows):
    failed, edit = _proposal()
    _unseen(_raw([failed], [_response(edit, rows)]))


@pytest.mark.parametrize("plain", [True, False])
def test_joint_address_and_port_repair_restores_both_fields(plain):
    expr = BOTH if plain else BOTH.replace("p:.ports", "p:[.ports[]?|.port]")
    failed, edit = _proposal(expr, BAD_IP)
    ports = [{"name": "http", "port": 8080}] if plain else [8080]
    members = [{"a": [address], "p": ports} for address in ("192.0.2.1", "192.0.2.2")]
    raw = _raw([failed], [_response(edit, [{"members": members}])])
    _exact(raw, joint=True)


@pytest.mark.parametrize("timing", ["before", "peer", "pending"])
def test_an_identical_bound_query_issued_before_the_error_is_visible_is_not_a_retry(timing):
    failed, edit = _proposal()
    good = _response(edit, [_ports([8080])])
    if timing == "before":
        raw = _raw([good], [failed])
    elif timing == "peer":
        raw = _raw([failed, good])
    else:
        raw = _raw([failed], [good])
        raw["messages"][3], raw["messages"][4] = raw["messages"][4], raw["messages"][3]
    _unseen(raw)


@pytest.mark.parametrize("damage", ["query", "scope", "api", "echo", "body", "image", "saved"])
def test_the_bound_projection_requires_the_whole_generated_request_and_a_verified_reply(damage):
    failed, edit = _proposal()
    if damage == "query":
        edit = edit.replace("if $slice.ports == null", "if $slice.ports != null")
    later = _response(edit, [_ports([8080])], version="v1" if damage == "api" else "discovery.k8s.io/v1")
    if damage == "scope":
        saved = later["result"]
        body = json.loads(saved["data"])
        body["scope"]["label_selector"] = saved["params"]["label_selector"] = "app=frontend"
        saved["data"] = json.dumps(body)
    raw = _raw([failed], [later])
    reply = raw["messages"][5]
    if damage == "echo":
        reply["content"] = reply["content"].replace("$slice", "$other", 1)
    elif damage == "body":
        reply["content"] = reply["content"].replace("8080", "9090")
    elif damage == "image":
        reply["images"] = ["synthetic"]
    elif damage == "saved":
        raw["tool_calls"][1]["result"]["params"]["jq_expr"] = REQUIRED
    _unseen(raw)


def _selected(wrapped, mode, *, reverse=False):
    """Use the same two populated slices, excluded control and Python oracle as the jq study."""
    case = next(
        item
        for item in controls._templates()
        if item.wrapped == wrapped and item.bad_address and item.ports == mode
    )
    data = controls._fixture(reverse)
    data["items"] = [s for s in data["items"] if s.get("ports")]
    rows = controls._expected(data, case)
    assert len(data["items"]) == 3 and len(rows[0] if wrapped else rows) == 2
    return *_proposal(case.text, BAD_IP), rows


@pytest.mark.parametrize("mode", ["numbers", "plain", "fields"])
@pytest.mark.parametrize("wrapped", [True, False])
def test_bound_projection_matches_the_synthetic_oracle_with_select_and_parent_ports(mode, wrapped):
    failed, edit, rows = _selected(wrapped, mode, reverse=wrapped)
    _exact(_raw([failed], [_response(edit, rows, total=3)]), joint=True)


@pytest.mark.parametrize("mode", ["numbers", "plain", "fields"])
def test_repeated_nested_values_must_also_agree_with_the_parent_projection(mode):
    failed, edit, rows = _selected(False, mode)
    # Change only the source list. Each endpoint copy agrees with every peer.
    rows[0]["listed"] = [{"name": "different", "port": 9999}]
    _without_ports(_raw([failed], [_response(edit, rows, total=3)]))


@pytest.mark.parametrize("wrong", [None, [], ["  "], [{"ip": "192.0.2.1"}]])
def test_a_joint_edit_must_not_claim_an_address_that_was_not_returned(wrong):
    failed, edit = _proposal(BOTH, BAD_IP)
    rows = [{"members": [{"a": wrong, "p": [{"port": 8080}]}]}]
    [hit] = _audit(_raw([failed], [_response(edit, rows)]))
    assert hit["status"] not in ("fields", "exact")
    assert all("addresses" not in item["fields"] for item in hit["followups"])


def test_alias_object_reads_the_port_by_source_not_by_output_label():
    original = REQUIRED.replace(".ports[] | .port", ".ports[] | {name: .port, port: .name}")
    failed, edit = _proposal(original)
    returned = _ports([{"name": 8080, "port": "http"}])
    _exact(_raw([failed], [_response(edit, [returned])]))
    _unseen(_raw([failed], [_response(edit, [_ports([{"name": "http", "port": 8080}])])]))


def test_stringified_ports_do_not_supply_numeric_evidence_even_in_the_exact_draft():
    expr = REQUIRED.replace(".ports[] | .port", r'.ports[] | "\(.port)"')
    failed, edit = _proposal(expr)
    _unseen(_raw([failed], [_response(edit, [_ports(["8080"])])]))


def test_exact_recovery_preserves_the_other_control_and_the_original_error_ambiguity():
    failed, edit = _proposal(PARTIAL)
    other = _response(".items[] | {listener: .ports}", [{"listener": [{"port": 8080}]}])
    both = _response(edit, [{"members": [{"a": ["192.0.2.1"], "p": [8080]}]}])
    [hit] = _audit(_raw([failed], [other, both]))
    assert hit["status"] == "exact"
    assert set(hit["possible_sources"]) == {"endpoints", "addresses", "nested_ports"}
    assert [(r["call"], r["fields"], r["exact"]) for r in hit["followups"]] == [
        (2, ["ports"], False),
        (3, ["addresses", "ports"], True),
    ]


_SOURCES = {"name": "http", "protocol": "TCP", "appProtocol": "http"}
_ALIASES = {"name": "label", "protocol": "transport", "appProtocol": "app"}


def _mixed_ports(raw_parent, original, projected):
    """An absent property on a raw object becomes null in a constructed jq object."""
    view = "[.ports[] | {n:.port, label:.name, transport:.protocol, app:.appProtocol}]"
    parent, nested = (".ports", view) if raw_parent else (view, ".ports")
    expr = BOTH.replace("{members:", "{listed:" + parent + ",members:").replace("p:.ports", "p:" + nested)
    failed, edit = _proposal(expr, BAD_IP)
    listed, p = (original, projected) if raw_parent else (projected, original)
    rows = [{"listed": [listed], "members": [{"a": ["192.0.2.1"], "p": [p]}]}]
    return _raw([failed], [_response(edit, rows)])


def _without_ports(raw):
    [hit] = _audit(raw)
    assert hit["status"] not in ("exact", "fields")
    assert all("ports" not in item["fields"] for item in hit["followups"])


@pytest.mark.parametrize("raw_parent", [False, True])
@pytest.mark.parametrize("key,other", [("name", "other"), ("protocol", "UDP"), ("appProtocol", "https")])
def test_same_port_number_does_not_mask_a_different_source_field(raw_parent, key, other):
    original = {"port": 8080, **_SOURCES}
    projected = {"n": 8080, **{alias: _SOURCES[name] for name, alias in _ALIASES.items()}}
    _exact(_mixed_ports(raw_parent, original, projected), joint=True)
    projected[_ALIASES[key]] = other
    _without_ports(_mixed_ports(raw_parent, original, projected))


@pytest.mark.parametrize("raw_parent", [False, True])
def test_missing_optional_properties_on_the_raw_port_project_as_explicit_null(raw_parent):
    original = {"port": 8080}
    projected = {"n": 8080, "label": None, "transport": None, "app": None}
    _exact(_mixed_ports(raw_parent, original, projected), joint=True)
    _without_ports(_mixed_ports(raw_parent, original, projected | {"transport": "TCP"}))
    _without_ports(_mixed_ports(raw_parent, original, projected | {"label": "http"}))
    _without_ports(_mixed_ports(raw_parent, {}, projected))
    del projected["label"]
    _without_ports(_mixed_ports(raw_parent, original, projected))


@pytest.mark.parametrize("change", [{"name": "other"}, {"protocol": "UDP"}, {"appProtocol": "https"}])
def test_two_members_of_the_same_slice_must_agree_on_the_entire_raw_port(change):
    failed, edit = _proposal(BOTH, BAD_IP)
    original = {"port": 8080, **_SOURCES}
    rows = [
        {
            "members": [
                {"a": ["192.0.2.1"], "p": [original]},
                {"a": ["192.0.2.2"], "p": [original | change]},
            ]
        }
    ]
    _without_ports(_raw([failed], [_response(edit, rows)]))


@pytest.mark.parametrize("alias", ["ready", "hosts"])
def test_flattened_strings_do_not_establish_readiness(alias):
    expr = REQUIRED.replace("{e:", "{" + alias + ":[.endpoints[].addresses[].ip], e:")
    failed, edit = _proposal(expr, BAD_IP)
    rows = [{alias: ["192.0.2.1", "192.0.2.2"], **_ports([8080])}]
    _, later = _exact(_raw([failed], [_response(edit, rows)]), joint=True)
    assert later["ready_label"] is (alias == "ready")


def test_matching_selector_and_output_cannot_turn_a_different_binding_into_the_edit():
    failed, edit = _proposal()
    changed = edit.replace("$slice", "$different")
    _unseen(_raw([failed], [_response(changed, [_ports([8080])])]))
