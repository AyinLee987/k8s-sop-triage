"""Closed-template checks on fully synthetic, linked Holmes conversations."""

import json
from copy import deepcopy

import pytest
from test_query_comparison import ITERATE, entry, history
from test_query_visibility import ERRORS, PRIVATE
from test_trajectory_draft import load, prepare_one

from scripts import endpoint_review
from triage import endpoint_query as eq
from triage import query_review, trajectory

VERSION = "discovery.k8s.io/v1"
BAD_IP = ERRORS["jq"].replace('"id"', '"ip"')
IP = ".items[] | {ready: [.endpoints[]?.addresses[]?.ip]}"
ADDRESS = IP.replace(".ip", "")
RAW = ".items[] | {e: [.endpoints[]? | {p: .ports}]}"
ARRAY = RAW.replace(".ports", "[.ports[]? | .port]")
REQUIRED = ARRAY.replace("ports[]?", "ports[]")
OK = [{"ready": [PRIVATE]}]
EMPTY = [{"e": [{"p": None}]}]


def query(expr, rows=(), err=None, *, kind="endpointslices", version=VERSION, **kwargs):
    call = entry(
        expr=expr,
        error=err,
        rows=len(rows),
        change={"kind": kind},
        scope={"resource": kind, "api_version": version},
        **kwargs,
    )
    result = call["result"]
    data = json.loads(result["data"])
    # An empty unfiltered projection needs an empty input. Tests for a filter
    # rejecting a nonempty page set the processed count explicitly.
    data.update(results=rows, total_items_processed=0 if err or not rows else max(10, len(rows)))
    result["data"] = json.dumps(data)
    return call


def review(*calls):
    raw = history(*([call] for call in calls))
    trace = trajectory.review(raw)
    before = deepcopy((raw, trace))
    rows = eq.assess(raw, trace)
    note = eq.inspect(raw, trace)
    assert (raw, trace) == before
    assert bool(note) == any(r["review"] == "check" for r in rows)
    text = json.dumps([rows, note], ensure_ascii=False) + (eq.markdown(note) if note else "")
    assert all(x not in text for x in (PRIVATE, "tool_call", "jq expression failed", "jq_expr", ".items"))
    return rows


def test_separate_exact_fix_from_readiness_and_from_original_reply_counts():
    first, second = query(IP, err=BAD_IP), query(ADDRESS, OK)
    before, after = review(first, second)
    assert before["issue"] == "address_index" and before["access"] == "direct"
    assert before["later"] == {"call": 2, "visible_from": 3, "addresses": 1}
    assert after["issue"] == "ready_label" and after["addresses_named_ready"] == 1
    assert before["visible_from"] == 2 and before["turn"] == 1
    assert "later" not in review(first)[0]
    assert "就绪" in eq.explain(after)
    raw = history([first], [second])
    rows = query_review.assess(raw, trajectory.review(raw))
    assert rows[0]["category"] == "jq_index" and rows[1]["category"] == "nonempty"
    assert rows[0]["comparison"]["call"] == 2
    assert not any("issue" in r or "later" in r for r in rows)


@pytest.mark.parametrize(
    "later",
    [
        query(ADDRESS + " ", OK),
        query(ADDRESS.replace("ready", "hosts"), [{"hosts": [PRIVATE]}]),
        query(ADDRESS, [{"other": [PRIVATE]}]),
        query(ADDRESS, [{"ready": []}]),
        query(ADDRESS, [{"ready": [None]}]),
        query(ADDRESS, [{"ready": True}]),
        query(ADDRESS),
        query(ADDRESS, OK, notes=["partial"]),
        query(ADDRESS, OK, version="v1"),
    ],
)
def test_later_comparison_requires_exact_deletion_and_address_evidence(later):
    assert "later" not in review(query(IP, err=BAD_IP), later)[0]


def test_same_round_is_never_a_correction():
    raw = history([query(IP, err=BAD_IP), query(ADDRESS, OK)])
    a, b = eq.assess(raw, trajectory.review(raw))
    assert a["visible_from"] > b["turn"] and "later" not in a


def test_later_cannot_use_conflicting_projection_of_same_endpoints():
    expr = ".items[] | {a: [.endpoints[].addresses[].ip], e:[.endpoints[]|{p:.ports}]}"
    later = query(expr.replace(".ip", ""), [{"a": [PRIVATE], "e": []}])
    before, after = review(query(expr, err=BAD_IP), later)
    assert "later" not in before and after["review"] == "unsupported"


@pytest.mark.parametrize(
    "select",
    [
        "",
        'select(.metadata.labels["demo"] | test("a|b")) | ',
        # Three distinct slices need three eligible names in this namespace.
        'select(.metadata.name=="a" or .metadata.name=="b" or .metadata.name=="c") | ',
    ],
)
@pytest.mark.parametrize("wrapped", [True, False])
@pytest.mark.parametrize(
    "project,empty,access",
    [
        (".ports", None, "plain"),
        ("[.ports[]? | {name,port}]", [], "optional"),
        ("[.ports[]?|.port]", [], "optional"),
    ],
)
def test_read_each_nested_port_field_and_count_visible_parent_ports(select, wrapped, project, empty, access):
    expr = ".items[] | " + select + "{top:[.ports[]|{n:.port}], members:[.endpoints[]?|{p:" + project + "}]}"
    rows = [
        {"top": [{"n": 80}, {"n": 443}], "members": [{"p": empty}, {"p": empty}]},
        {"top": [], "members": [{"p": empty}]},
        {"top": [{"n": 80}], "members": []},
    ]
    if wrapped:
        expr, rows = "[" + expr + "]", [rows]
    (row,) = review(query(expr, rows))
    assert row["issue"] == "port_missing" and row["access"] == access
    assert row["endpoint_rows"] == 3 and row["slices_with_ports"] == 1
    assert "同一回包" in eq.explain(row)


@pytest.mark.parametrize(
    "view,values,expected",
    [
        (".ports", [{"port": 80}], 1),
        ("[.ports[]|.port]", [80, 443], 1),
        ("[.ports[]|.port]", [True], 0),
        ("[.ports[]|.port]", [0], 0),
        ("[.ports[]|.port]", [80.0], 0),
        ("[.ports[]|.port]", [65536], 0),
        ("[.ports[]|{n:.name}]", [{"n": 80}], 0),
        (r'[.ports[]|"\(.port)"]', ["80"], 0),
    ],
)
def test_only_visible_integer_projections_supply_parent_port_evidence(view, values, expected):
    expr = RAW.replace("{e:", "{s:" + view + ",e:")
    (row,) = review(query(expr, [{"s": values, **EMPTY[0]}]))
    assert row["slices_with_ports"] == expected


@pytest.mark.parametrize(
    "rows",
    [
        [],
        [{}],
        [None],
        [{"e": []}],
        [{"e": {}}],
        [{"e": [{"p": []}]}],
        [{"e": [{"p": False}]}],
        [{"e": [{"p": [80]}]}],
        [{"e": [{"p": None}, {"p": [80]}]}],
        [{"e": [{"p": None, "z": 1}]}],
        [{"e": [{}]}],
        [{"e": [None]}],
        [{"e": [{"p": None}], "other": None}],
    ],
)
def test_no_claim_of_port_loss_without_corresponding_data(rows):
    (row,) = review(query(RAW, rows))
    assert "issue" not in row


@pytest.mark.parametrize(
    "kind,version",
    [
        ("endpoints", "v1"),
        ("endpoints", VERSION),
        ("endpointslices", "v1"),
        ("endpointslices", "discovery.k8s.io/v1beta1"),
        ("custom", VERSION),
    ],
)
def test_not_applied_to_other_apis(kind, version):
    assert review(query(IP, err=BAD_IP, kind=kind, version=version)) == []


@pytest.mark.parametrize(
    "expr",
    [
        REQUIRED,
        REQUIRED.replace(".endpoints[]?", "(.endpoints // [])[]"),
        REQUIRED.replace(".ports[] | .port", ".ports[] | {n:.port}"),
    ],
)
def test_iterate_requires_visible_error_and_nested_nonoptional_ports(expr):
    (row,) = review(query(expr, err=ITERATE))
    assert row["issue"] == "port_iteration"
    assert "issue" not in review(query(expr, err=BAD_IP))[0]
    assert "issue" not in review(query(expr.replace("{e:", "{s:[.ports[]|.port],e:"), err=ITERATE))[0]


@pytest.mark.parametrize(
    "expr",
    [
        RAW,
        ARRAY,
        ".items[]|{s:[.ports[]|.port]}",
        ".items[] | {eps:[.endpoints[]|{ready:.conditions.ready}]}",
    ],
)
def test_other_null_iterations_are_not_automatically_missing_ports(expr):
    assert "issue" not in review(query(expr, err=ITERATE))[0]


@pytest.mark.parametrize("extra", ["", ", port: .ports", ", ports: [.ports[]?|.port]"])
@pytest.mark.parametrize("path", [".addresses[].ip", ".addresses[]?.ip"])
def test_joint_mistake_is_one_error_with_a_separate_static_warning(path, extra):
    expr = ".items[]|{members:[.endpoints[]|{a:[" + path + "]" + extra + "}]}"
    (row,) = review(query(expr, err=BAD_IP))
    assert row["issue"] == "address_index" and row["access"] == "nested"
    assert row["also_reads_nested_ports"] is bool(extra)
    assert ("只修地址" in eq.explain(row)) == bool(extra)
    assert "issue" not in review(query(expr, err=ERRORS["jq"]))[0]


def test_empty_filtered_list_does_not_prove_runtime_failure():
    filtered = IP.replace("|", '| select(.metadata.name == "demo") |')
    (row,) = review(query(filtered))
    assert row["category"] == "empty" and row["issue"] == "untested_address"
    assert "未报告" in eq.explain(row)


@pytest.mark.parametrize(
    "expr",
    [
        '.items[]|{e:[.endpoints[]|{p:".ports"}]}',
        '.items[]|{e:[.endpoints[]|{p:"\\(.ports)"}]}',
        ".items[]|{e:[.endpoints[]|{p:.ports,p:.metadata.name}]}",
        ".items[]|{e:[.endpoints[]|{p:.ports}], e:[]}",
        ".items[]|{e:[.endpoints[]|{p:.ports // []}]}",
        ".items[]|{e:[.endpoints[]|{p:.ports | length}]}",
        ".items[]|{e:[.endpoints[]|{p:.po rts}]}",
        ".items[]|{e:[.endpoints[]|{p: .ports?}]}",
        ".items[]|{e:[.endpoints[]|{p: .ports}]}|map(.)",
        ".items[]|{e:[.endpoints[]|.spec|{p: .ports}]}",
        ".items[]|{e:[.endpoints[]|{p: .ports}]",
        ".items[]|{e:[.endpoints[]|{p: .ports}]}]",
        ".items[]|{e:[.endpoints[]|{p:$slice.ports}]}",
        ".items[]|{e:[.endpoints[]|{p:.ports}]} # skip",
        ".items[]|{e:[.endpoints[]|{p:.ports}]} // {}",
        '.items[]|select(.metadata.labels["bad\\q"]=="yes")|{e:[.endpoints[]|{p:.ports}]}',
        '.items[]|select(.metadata.labels["x"]=="\\(.ports)")|{e:[.endpoints[]|{p:.ports}]}',
        ".items[]|select(.metadata.name==@)|{e:[.endpoints[]|{p:.ports}]}",
        " " * 4096 + RAW,
        ".items[]|{e:" + "[" * 100 + "x" + "]" * 100 + "}",
    ],
)
def test_no_keyword_matching_during_unsupported_or_malformed_expressions(expr):
    (row,) = review(query(expr, EMPTY))
    assert row["review"] == "unsupported"


@pytest.mark.parametrize(
    "bad", ["scope", "params", "compacted", "error", "name", "unmatched", "body", "notice"]
)
def test_only_complete_verified_queries_are_in_scope(bad):
    raw = history([query(RAW, EMPTY)])
    call = raw["tool_calls"][0]["result"]
    msg = raw["messages"][3]
    if bad == "scope":
        body = json.loads(call["data"])
        body["scope"]["resource"] = "other"
        msg["content"] = call["data"] = json.dumps(body)
    elif bad == "params":
        call["params"]["jq_expr"] = IP
    elif bad == "compacted":
        raw["num_compactions"] = 1
    elif bad == "error":
        msg["status"] = "error"
    elif bad == "name":
        msg["name"] = "other"
    elif bad == "unmatched":
        msg["tool_call_id"] = PRIVATE
    elif bad == "body":
        msg["content"] = "{}"
    else:
        body = json.loads(call["data"])
        body["notes"] = ["partial"]
        msg["content"] = call["data"] = json.dumps(body)
    assert eq.assess(raw, trajectory.review(raw)) == []


def test_review_summary_and_notes_are_local_only(tmp_path):
    raw = history([query(IP, err=BAD_IP)], [query(ADDRESS, OK)], [query(RAW, EMPTY)])
    _, batch, draft = prepare_one(tmp_path, raw)
    trace = load(batch / "packets" / f"{draft.parent.name}.json")["trace"]
    assert "endpoints" not in trace and trace["state"] == "no_flags"
    assert not draft.exists()
    note = load(draft.with_name("endpoints.json"))
    assert len(note["findings"]) == 3
    text = (batch / "local/endpoints.md").read_text(encoding="utf8")
    assert "仅删除" in text and "就绪" in text and "null" in text and PRIVATE not in text
    summary = endpoint_review.summarize([dict(r, run="example") for r in note["findings"]])
    assert summary["runs"] == summary["flagged_runs"] == summary["later_address_only_edits"] == 1
    assert summary["nested_port_fields"] == {"empty_array": 0, "null": 1}


def test_cli_refuses_overwrite_and_does_not_read_unrelated_inputs(tmp_path, monkeypatch):
    path = tmp_path / "summary.json"
    monkeypatch.setattr(endpoint_review, "reproduce", lambda: {"summary": {"queries": 0}})
    assert endpoint_review.main(["--out", str(path)]) == 0
    assert load(path) == {"summary": {"queries": 0}}
    monkeypatch.setattr(endpoint_review, "reproduce", lambda: pytest.fail("already exists"))
    with pytest.raises(SystemExit):
        endpoint_review.main(["--out", str(path)])
    assert load(path) == {"summary": {"queries": 0}}
