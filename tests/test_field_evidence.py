"""Only the selected object's visible fields can substantiate an object assessment."""

import json
from copy import deepcopy
from itertools import permutations

import pytest
from test_table_columns import _APP_OK, _LABEL_OK, _NAME, _PORT_OK, _TYPE, _table
from test_tool_localization_query import _raw

from triage import field_evidence as fields

_SERVICE = (_NAME, _PORT_OK, _APP_OK)
_SLICE = (_NAME, _LABEL_OK)
_GOOD = {
    _NAME: "private-a",
    _PORT_OK: "80,443",
    _APP_OK: "application",
    _TYPE: "ClusterIP",
    _LABEL_OK: "destination",
}


def _pair(*rows, layout=_SERVICE, kind="services", **options):
    item = _table(kind, ",".join(layout), count=len(rows), **options)
    data = item["result"]
    data["data"] = json.dumps({**json.loads(data["data"]), "rows": list(rows)})
    messages = _raw([item])["messages"]
    (req,) = [r for m in messages for r in m.get("tool_calls") or ()]
    (reply,) = [m for m in messages if m["role"] == "tool"]
    return req, reply


def _assess(*pair, **kw):
    before = deepcopy(pair)
    result = fields.table(*pair, **kw)
    assert pair == before
    assert not any(key in repr(result) for key in ("private", "destination", "application", "80,443", "SYNTH"))
    return result


@pytest.mark.parametrize(
    "layout", [p for layout in (_SERVICE, (*_SERVICE, _TYPE), _SLICE) for p in permutations(layout)]
)
@pytest.mark.parametrize("reverse", [True, False])
def test_columns_are_bound_by_path_and_rows_by_name(layout, reverse):
    kind = "services" if _APP_OK in layout else "endpointslices"
    missing = _APP_OK if kind == "services" else _LABEL_OK
    rows = [
        "   ".join(row[k] for k in layout)
        for row in ({**_GOOD, missing: "<none>"}, {**_GOOD, _NAME: "private-b"})
    ]
    pair = _pair(*(rows[::-1] if reverse else rows), layout=layout, kind=kind)
    assert _assess(*pair) == {"scope": "page", "state": "partial", "rows": 2, "populated": 1}
    assert _assess(*pair, target="private-a") == {
        "scope": "object",
        "state": "missing",
        "rows": 1,
        "populated": 0,
    }
    assert _assess(*pair, target="private-b") == {
        "scope": "object",
        "state": "complete",
        "rows": 1,
        "populated": 1,
    }
    assert _assess(*pair, target="private") == {"scope": "object", "state": "absent", "rows": 0, "populated": 0}


@pytest.mark.parametrize(
    "ports,app,state",
    [
        ("<none>", "a", "missing"),
        ("1,65535", "value", "complete"),
        ("<none>", "<none>", "missing"),
        ("0", "a", "unverified"),
        ("1,,80", "a", "unverified"),
        ("01", "a", "unverified"),
        ("65536", "a", "unverified"),
        ("1,80", "-bad", "unverified"),
        ("1", "x" * 64, "unverified"),
        ("80", "<nil>", "unverified"),
        ("1", "a\nb", "unverified"),
        ("1", "a\tb", "unverified"),
        ("1", "a\n", "unverified"),
        ("1", "a\u200b", "unverified"),
        ("1", "a b", "unverified"),
        ("80", "a/b", "unverified"),
    ],
)
def test_visible_tokens(ports, app, state):
    result = _assess(*_pair(f"private-a {ports} {app}"))
    assert result["state"] == state


@pytest.mark.parametrize(
    "rows,options",
    [
        ([], {}),
        (["private-a 80 a", "private-a 81 b"], {}),
        (["private-a"], {}),
        (["a a"], {"layout": (_NAME, "B:.metadata.name")}),
        (["a 80 a extra"], {"layout": (*_SERVICE, "B:.metadata.creationTimestamp")}),
        (["private-a 80 a"], {"header": "mismatch"}),
        (["private-a 80 a"], {"label": "app=b"}),
        (["private-a 80 a"], {"field": "metadata.name=other"}),
        (["private-a 80 a"], {"pattern": "a"}),
        (["private-a 80 a"], {"namespace": "other"}),
        (["private-a 80 a"], {"error": "private-warning"}),
        (["private-a 80 a"], {"kind": "pods"}),
        (["private-a bad."], {"layout": _SLICE, "kind": "endpointslices"}),
        (["private-a 80 a", "private-b 81 b"], {"field": "metadata.name=private-a"}),
    ],
)
def test_abstain_on_unverified_layout_or_scope(rows, options):
    assert _assess(*_pair(*rows, **options)) == {"state": "unverified"}


@pytest.mark.parametrize(
    "key,value",
    [
        ("status", "error"),
        ("tool_call_id", "private-other"),
        ("name", "kubernetes_jq_query"),
        ("data", "private"),
        ("params", {}),
        ("tool_calls", []),
        ("images", [{}]),
        ("return_code", True),
        ("content", "private"),
    ],
)
def test_another_receipt_cannot_supply_the_fields(key, value):
    req, reply = _pair("private-a 80 a", field="metadata.name=private-a")
    assert _assess(req, reply)["state"] == "complete"
    reply[key] = value
    assert _assess(req, reply) == {"state": "unverified"}


@pytest.mark.parametrize("target", ["", False, 1, [], {}, "-", " private-a", "private-a\n"])
def test_bad_targets_do_not_fall_back_to_the_page(target):
    assert _assess(*_pair("private-a 80 a"), target=target) == {"state": "unverified"}
