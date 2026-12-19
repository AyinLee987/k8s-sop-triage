"""Compare individual draft column locations with independent, pinned parser controls."""

import json
from copy import deepcopy
from pathlib import Path

import pytest
from test_table_columns import (
    _APP,
    _IMAGE_ERROR,
    _LABEL,
    _LABEL_ERROR,
    _NAME,
    _PORT,
    _SECOND,
    _SERVICE_ERROR,
    _table,
)
from test_tool_localization_query import _raw

from triage import decision_columns as dc
from triage import decision_drift, query_preflight

_CASES = json.loads(
    (Path(__file__).parents[1] / "experiments/kubequery/column_forms.json").read_text(encoding="utf8")
)


def _messages(calls):
    h = _raw(calls)["messages"]
    first = next(i for i, m in enumerate(h) if m["role"] == "assistant")
    return h[first:]


def _checks(h):
    before = deepcopy(h)
    drafts, replies = [], []
    n = turn = 0
    for i, m in enumerate(h):
        if m["role"] != "assistant":
            continue
        turn += 1
        todo = []
        for req in m.get("tool_calls") or ():
            n += 1
            todo.append((n, req))
        for note in dc.checks(h[:i], turn, todo):
            (drafts if note["stage"] == "draft" else replies).append(note)
    assert before == h
    assert not any(
        token in json.dumps([drafts, replies])
        for token in ("private", "SYNTH", "namespace", "labels", "selector", "invalid array")
    )
    return drafts, replies


@pytest.mark.parametrize("kind,expr", [(k, e) for k, es in _CASES.items() for e in es])
def test_fixed_client_go_controls_before_first_response(kind, expr):
    for ix in range(1, 4):
        cols = ["A:.metadata.name", "B:.spec.ports[*].name"]
        cols.insert(ix - 1, "DUMMY:" + expr)
        msg = _messages([_table("jobs", ",".join(cols), error=_LABEL_ERROR)])[:1]
        drafts, replies = _checks(msg)
        assert not replies
        if kind == "normal":
            assert not drafts
        else:
            assert drafts == [
                {
                    "turn": 1,
                    "stage": "draft",
                    "kind": "invalid_column_path",
                    "issued": 1,
                    "prior": [],
                    "problems": [{"column": ix, "reason": kind}],
                }
            ]
        assert query_preflight.risk(msg[0]["tool_calls"][0], 1, 1) is None


def test_only_the_first_bad_column_has_an_actual_diagnostic():
    calls = [
        _table("services", f"{_NAME},{_PORT},{_APP}", error=_SERVICE_ERROR),
        _table("endpointslices", _LABEL, error=_LABEL_ERROR),
        _table("deployments", _SECOND, error=_IMAGE_ERROR),
    ]
    h = _messages(calls)
    for _ in range(2):
        drafts, replies = _checks(h)
        assert drafts == _checks(h[:1])[0]
        assert [d["issued"] for d in drafts] == [1, 2]
        assert [p["column"] for p in drafts[0]["problems"]] == [2, 3]
        assert replies == [
            {"turn": 1, "visible_from": 2, "issued": 1, "stage": "reply", "column": 2},
            {"turn": 1, "visible_from": 2, "issued": 2, "stage": "reply", "column": 1},
        ]
        h[1:4] = reversed(h[1:4])


@pytest.mark.parametrize("suffix", ["", ".port", ".name", ".protocol", ".targetPort"])
@pytest.mark.parametrize("bad_column", [1, 2])
def test_service_port_empty_index_is_legal_but_its_neighbor_is_not(suffix, bad_column):
    error = "error: invalid array index .spec.selector.app"
    good = "P:.spec.ports[]" + suffix
    columns = f"{_APP},{good}" if bad_column == 1 else f"{good},{_APP}"
    h = _messages([_table("services", columns, error=error)])
    req = h[0]["tool_calls"][0]
    assert query_preflight.risk(req, 1, 1) is None
    drafts, replies = _checks(h)
    assert [d["problems"] for d in drafts] == [[{"column": bad_column, "reason": "wrapped_path"}]]
    assert replies == [{"turn": 1, "visible_from": 2, "issued": 1, "stage": "reply", "column": bad_column}]
    assert _checks(_messages([_table("services", good, error=error)])) == ([], [])
    assert _checks(_messages([_table("services", columns, error=_SERVICE_ERROR)])) == (drafts, [])


@pytest.mark.parametrize(
    "kind,path",
    [
        ("pods", ".spec.ports[].port"),
        ("services", ".spec.ports[].unknown"),
        ("services", ".spec.ports[][].port"),
        ("services", ".spec.ports[].port.x"),
    ],
)
def test_do_not_generalize_single_item_control(kind, path):
    columns = "P:" + path + "," + _APP
    h = _messages([_table(kind, columns, error="error: invalid array index .spec.selector.app")])
    assert _checks(h) == ([], [])


@pytest.mark.parametrize("columns", [_APP, _APP + "," + _PORT])
def test_order_does_not_affect_detection_or_grant_repair(columns):
    error = "error: invalid array index .spec.selector.app"
    h = _messages([_table("services", columns, error=error)])
    req = h[0]["tool_calls"][0]
    assert query_preflight.risk(req, 1, 1) is None
    drafts, replies = _checks(h)
    assert [r["column"] for r in drafts[0]["problems"]] == list(range(1, columns.count(",") + 2))
    assert replies[0]["column"] == 1
    req["function"]["arguments"] = json.dumps({"kind": "services", "columns": columns})
    assert _checks(h) == (drafts, [])


@pytest.mark.parametrize(
    "columns",
    [
        "A:.spec.containers[1].image",
        "A:.spec.items[*].name",
        "A:.spec.list[-2:]",
        "A:.status[?(@.x)]",
        "A:.spec['test']",
        "A:.spec['a','b']",
        "A:.spec[a]",
        "A:.spec.x,A:[.status.phase]",
        "A:[.thing],B:garbage",
        "A:[.thing] \n",
        "A:[.thing],no_colon",
        "A:" + "." + "a" * 4096,
        "A:" + ".a" * 1999 + "[x]",
        ",".join(["A:[.status.phase]"] + [f"C{i}:.spec" for i in range(64)]),
    ],
)
def test_unsupported_projections_do_not_yield_partial_positions(columns):
    assert not dc._projection(columns)


@pytest.mark.parametrize("fault", ["header", "status", "echo", "body", "name", "second", "scope", "extra"])
def test_receipt_distortion_does_not_change_the_draft_or_confirm_a_second_column(fault):
    h = _messages([_table("services", _PORT + "," + _APP, error=_SERVICE_ERROR)])
    drafts, replies = _checks(h)
    assert drafts and replies
    msg = h[1]
    if fault in ("name", "status"):
        msg[fault] = "other"
    elif fault == "header":
        msg["content"] = msg["content"].split("tool_call_metadata=")[-1]
    else:
        before, after = {
            "echo": ("PORT_27:", "PORT_28:"),
            "body": ("invalid array index", "array index out of bounds"),
            "second": (".spec.ports[", ".spec.selector.app"),
            "scope": ("boutique", "another"),
            "extra": ("invalid array index", "warning invalid array index"),
        }[fault]
        p, sep, t = msg["content"].rpartition(before)
        assert sep
        msg["content"] = p + after + t
    assert _checks(h) == (drafts, [])


def _first_columns(kind, columns):
    """A later malformed request must not hide a provable earlier field mistake."""
    calls = [_table(kind, columns, count=1)]
    h = _messages(calls)[:2]
    later = deepcopy(h[0])
    later["tool_calls"][0]["id"] = "later"
    later["tool_calls"][0]["function"]["arguments"] = "{"
    draft = decision_drift.pending(h[:1], compacted=False)
    report = decision_drift.locate([*h, later], compacted=False)
    return decision_drift.first_verified(draft), decision_drift.first_verified(report)


@pytest.mark.parametrize("suffix", ["", ".port", ".name", ".protocol", ".targetPort"])
@pytest.mark.parametrize("index", [1, 2])
@pytest.mark.parametrize("field", ["labels", "annotations"])
def test_service_port_never_hides_a_dotted_key_in_another_column(suffix, index, field):
    team = f"TEAM:.metadata.{field}.company.example/team"
    columns = ["P:.spec.ports[]" + suffix]
    columns.insert(index - 1, team)
    draft, later = _first_columns("services", ",".join(columns))
    assert (
        draft
        == later
        == [
            {
                "kind": "metadata_path",
                "metadata": [{"column": index, "map": field}],
                "turn": 1,
                "issued": 1,
                "prior": [],
                "verified_from": 1,
                "verified_by": "draft",
            }
        ]
    )
    columns[index - 1] = team.replace("company.", "company\\.")
    before, after = _first_columns("services", ",".join(columns))
    assert not before and [(d["turn"], d["kind"]) for d in after] == [(2, "invalid_arguments")]


@pytest.mark.parametrize(
    "kind,path",
    [
        ("pods", ".spec.ports[].port"),
        ("services", ".spec.ports[].unknown"),
        ("services", ".spec.ports[][].name"),
        ("services", ".spec.ports[].port.x"),
    ],
)
def test_unverified_port_neighbor_does_not_widen_metadata_grammar(kind, path):
    draft, later = _first_columns(kind, f"TEAM:.metadata.labels.company.example/team,P:{path}")
    assert not draft and [d["turn"] for d in later] == [2]
