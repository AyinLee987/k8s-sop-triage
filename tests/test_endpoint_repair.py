"""Only confirmed local EndpointSlice evidence can produce a candidate edit."""

import json
from copy import deepcopy

import pytest
from test_endpoint_query import (
    ADDRESS,
    ARRAY,
    BAD_IP,
    EMPTY,
    IP,
    ITERATE,
    OK,
    PRIVATE,
    RAW,
    REQUIRED,
    history,
    query,
)
from test_trajectory_draft import load, prepare_one

from scripts import endpoint_review
from triage import endpoint_query, endpoint_repair, trajectory

MIXED = '.items[] | select(.metadata.labels["suite.ip"]=="chosen.ports") | {p:.ports, e:[.endpoints[]?|{x:[.addresses[].ip], y:[.ports[]?|.port]}]}'
PARENT = ARRAY.replace("{e:", "{ports: [.ports[] | {n:.port}], e:")


def inspect(*items):
    raw = history(*([deepcopy(entry)] for entry in items))
    trace = trajectory.review(raw)
    before = deepcopy((raw, trace))
    results = list(endpoint_repair.proposals(raw, trace))
    note = endpoint_repair.inspect(raw, trace)
    public = endpoint_review._edits(raw, trace, endpoint_query.assess(raw, trace))
    assert len(results) == len(public)
    assert before == (raw, trace)
    exported = repr(results) + json.dumps([public, note]) + (endpoint_repair.markdown(note) if note else "")
    assert all(
        value not in exported
        for value in [
            PRIVATE,
            "suite.ip",
            "tool_call_id",
            "jq_expr",
            "chosen.ports",
            ".items[]",
            "jq expression failed",
        ]
    )
    return results


def test_direct_address_matches_later_query_but_future_does_not_change_candidate():
    first = query(IP, err=BAD_IP)
    (solo,) = inspect(first)
    later = query(ADDRESS, OK)
    before, after = inspect(first, later)
    assert before == solo and before.summary["review_ready"]
    assert before.params == {**first["result"]["params"], "jq_expr": ADDRESS}
    assert before.reconstructed is None
    assert after.params is after.reconstructed is None
    assert after.summary["action"] == "clarify_ready"
    raw = history([first], [later])
    report = endpoint_review._edits(
        raw, trajectory.review(raw), endpoint_query.assess(raw, trajectory.review(raw))
    )
    assert report[0] == {**solo.summary, "later_match": 2}
    assert "later_match" not in report[1]


@pytest.mark.parametrize("wrapped", [True, False])
@pytest.mark.parametrize("scope", [".items[] | ", ".items | .[] | "])
def test_joint_edit_changes_only_field_access_and_preserves_literals_and_selectors(wrapped, scope):
    text = MIXED.replace(".items[] | ", scope)
    if wrapped:
        text = "[" + text + "]"
    expected = (
        text.replace("| {p:", "| . as $slice | {p:")
        .replace(".addresses[].ip", ".addresses[]")
        .replace("[.ports[]?|.port]", "if $slice.ports == null then null else [$slice.ports[]?|.port] end")
    )
    item = query(text, err=BAD_IP)
    (draft,) = inspect(item)
    assert draft.params == {**item["result"]["params"], "jq_expr": expected}
    assert draft.summary["edits"] == ["drop_ip", "slice_ports", "preserve_missing"]
    assert endpoint_repair._rewrite(expected) is None


@pytest.mark.parametrize(
    "nested,expected",
    [
        ("ports", "ports: $slice.ports"),
        ("x: .ports", "x: $slice.ports"),
        (
            "x: [.ports[] | {port,name}]",
            "x: if $slice.ports == null then null else [$slice.ports[] | {port,name}] end",
        ),
        (
            r'x:[.ports[]?|"\(.port)"]',
            r'x:if $slice.ports == null then null else [$slice.ports[]?|"\(.port)"] end',
        ),
    ],
)
def test_alias_and_shorthand_preserve_surrounding_whitespace(nested, expected):
    text = (
        r'.items[] | select(.metadata.name=="x\",}.ip{.ports") | {s:[.endpoints[]|{ '
        + nested
        + " , r:.conditions.ready}]}"
    )
    repaired = endpoint_repair._rewrite(text)
    assert repaired == text.replace("| {s:", "| . as $slice | {s:").replace(
        "{ " + nested + " ,", "{ " + expected + " ,"
    )


def test_nonempty_missing_field_and_required_iteration_have_different_proposals():
    plain, required = inspect(query(RAW, EMPTY), query(REQUIRED, err=ITERATE))
    assert plain.summary["edits"] == ["slice_ports"]
    assert required.summary["edits"] == ["slice_ports", "preserve_missing"]
    assert "$slice.ports" in plain.params["jq_expr"] and "then null" in required.params["jq_expr"]


@pytest.mark.parametrize(
    "expr",
    [
        ".items[]|{p:.ports}",
        ".items[]|{m:[.endpoints[]|{ready:.conditions.ready}]}",
        ".subsets[]|{a:[.addresses[].ip]}",
        '.items[]|{s:".addresses[].ip"}',
        '.items[]|{x:.metadata.labels[".addresses[].ip"]}',
        ".items[] as $slice|{x:[.endpoints[]|{p:$slice.ports}]}",
        ".items[]|{e:[.endpoints[]|{p:.ports,p:.name}]}",
        '.items[]|{e:[.endpoints[]|{p:.ports}]} | error("stop")',
        ".items[]|{e:[.endpoints[]|{p:.ports}]} # query",
        None,
        [],
        {},
        123,
    ],
)
def test_no_edits_for_correct_or_unsupported_inputs(expr):
    assert endpoint_repair._rewrite(expr) is None


def _row(numbers, n):
    return {"ports": [{"n": x} for x in numbers], "e": [{"p": []} for _ in range(n)]}


@pytest.mark.parametrize("wrap", [True, False])
def test_reuse_keeps_each_endpoint_on_its_own_slice_with_no_alias_between_members(wrap):
    rows = [_row([100, 200], 2), _row([300], 1), _row([], 0)]
    expr = PARENT
    if wrap:
        rows = [rows]
        expr = "[" + expr + "]"
    before = deepcopy(rows)
    (item,) = inspect(query(expr, rows))
    assert item.params is None
    assert item.summary["action"] == "reuse" and item.summary["slice_rows"] == 2
    assert item.summary["endpoint_rows"] == 3
    changed = item.reconstructed[0] if wrap else item.reconstructed
    assert [r["e"] for r in changed] == [[{"p": [100, 200]}, {"p": [100, 200]}], [{"p": [300]}], []]
    changed[0]["e"][0]["p"].append(80)
    assert changed[0]["e"][1]["p"] == [100, 200] and rows == before


@pytest.mark.parametrize("ports", [[], [False], [None], [0], [65536], ["80"], [80.0]])
def test_one_unusable_parent_forbids_partial_reconstruction(ports):
    rows = [_row([80], 1), _row(ports, 1)]
    (item,) = inspect(query(PARENT, rows))
    assert item.summary["action"] == "draft" and item.reconstructed is None


def test_no_fabricated_result_when_parent_only_has_numbers_and_child_needs_names():
    rows = [_row([80], 1)]
    (item,) = inspect(query(PARENT.replace(".ports[]? | .port", ".ports[]? | {port,name}"), rows))
    assert item.summary["action"] == "draft" and item.reconstructed is None


@pytest.mark.parametrize(
    "params",
    [
        {"err": BAD_IP, "version": "v1"},
        {"err": BAD_IP, "kind": "endpoints"},
        {"err": BAD_IP, "notes": ["truncated"]},
        {"err": ITERATE},
    ],
)
def test_no_preview_outside_the_confirmed_shape(params):
    assert inspect(query(IP, **params)) == []


def test_empty_reply_never_creates_a_request_or_reconstruction():
    (item,) = inspect(query(IP))
    assert item.summary["action"] == "hold"
    assert item.params is item.reconstructed is None


def test_no_unverified_edit_after_correlation_or_header_damage():
    raw = history([query(IP, err=BAD_IP)])
    trace = trajectory.review(raw)
    raw["messages"][3]["content"] += "invalid"
    assert endpoint_repair.inspect(raw, trace) is None


def test_late_projection_expanding_over_limit_is_held():
    item = query(" " * (4096 - len(REQUIRED)) + REQUIRED, err=ITERATE)
    (proposal,) = inspect(item)
    assert proposal.summary["action"] == "hold" and proposal.params is None


def test_note_and_cli_publish_only_the_local_plan(tmp_path, monkeypatch):
    raw = history([query(MIXED, err=BAD_IP)], [query(PARENT, [_row([4200], 1)])])
    _, batch, draft = prepare_one(tmp_path, raw)
    note = load(draft.with_name("endpoint_edits.json"))
    assert [r["action"] for r in note["proposals"]] == ["draft", "reuse"]
    text = (batch / "local/endpoint_edits.md").read_text(encoding="utf8")
    assert (
        "端口" in text and "重建" in text and all(x not in text for x in ("4200", "suite.ip", "chosen.ports"))
    )
    packet = load(batch / "packets" / f"{draft.parent.name}.json")
    assert "endpoint_edits" not in packet["trace"] and not draft.exists()
    src = tmp_path / "FL01-r1.json"
    src.write_text(json.dumps(raw), encoding="utf8")
    monkeypatch.setattr(endpoint_review.trajectory_cost, "FILES", (src.name,))
    monkeypatch.setattr(endpoint_review.trajectory_cost, "sources", lambda _: [src])
    out = tmp_path / "preview.json"
    assert endpoint_review.main(["--repairs", "--out", str(out)]) == 0
    result = load(out)
    assert result["summary"]["actions"] == {"draft": 1, "reuse": 1}
    assert result["summary"]["reconstructed_endpoint_rows"] == 1
    assert all(s not in json.dumps(result) for s in ("suite.ip", "chosen.ports", "4200", PRIVATE))
    with pytest.raises(SystemExit):
        endpoint_review.main(["--repairs", "--out", str(out)])


def test_conflicting_review_and_preview_never_produce_a_partial_total():
    raw = history([query(IP, err=BAD_IP)])
    trace = trajectory.review(raw)
    with pytest.raises(ValueError):
        endpoint_review._edits(raw, trace, [])
    rows = endpoint_query.assess(raw, trace)
    rows[0]["turn"] += 1
    with pytest.raises(ValueError):
        endpoint_review._edits(raw, trace, rows)
