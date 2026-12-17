"""Do not accept repeated or explicitly excluded EndpointSlice objects as port evidence."""

import json

import pytest
from test_endpoint_port_fields import need, read
from test_endpoint_projected_scope import _expect, _page
from test_endpoint_query import ITERATE, query
from test_tool_localization_query import _raw

_SERVICE = "kubernetes.io/service-name"


def _records(namespaces, *, wrapped, same, reverse, protocol):
    filtered = '.items[] | select(.metadata.name=="red") | '
    error = query(need("{protocol}").replace(".items[] | ", filtered), err=ITERATE)
    expr = filtered + "{x:.metadata.name,ns:.metadata.namespace,p:[.ports[]?|{protocol}]}"
    rows = [
        {"x": "red", "ns": ns, "p": [{"protocol": "TCP" if j == 0 else protocol}]}
        for j, ns in enumerate(namespaces)
    ]
    if reverse:
        rows.reverse()
    reply = query("[" + expr + "]" if wrapped else expr, [rows] if wrapped else rows)
    if not same:
        for call in (error, reply):
            result = call["result"]
            data = json.loads(result["data"])
            data["scope"]["namespace"] = result["params"]["namespace"] = None
            result["data"] = json.dumps(data)
    return _raw([error], [reply])


@pytest.mark.parametrize("wrapped", [False, True])
@pytest.mark.parametrize("reverse", [False, True])
@pytest.mark.parametrize("protocol", ["TCP", "UDP"])
def test_duplicate_name_within_a_namespace_never_certifies_a_protocol(wrapped, reverse, protocol):
    raw = _records(["boutique", "boutique"], wrapped=wrapped, same=True, reverse=reverse, protocol=protocol)
    (group,) = read(raw)
    assert group["coverage"] == "none"


@pytest.mark.parametrize("second", ["alpha", "beta"])
def test_projected_namespaces_distinguish_names_outside_a_fixed_namespace(second):
    raw = _records(["alpha", second], wrapped=False, same=False, reverse=False, protocol="TCP")
    (group,) = read(raw)
    assert group["first_full"] == ([2] if second == "beta" else [])


@pytest.mark.parametrize("all_labels", [True, False])
@pytest.mark.parametrize("op", ["", "!"])
@pytest.mark.parametrize("value", ["", None, "frontend"])
def test_explicit_label_absence_differs_from_an_empty_value(all_labels, op, value):
    source = ".metadata.labels"
    if all_labels:
        row = {"key": {} if value is None else {_SERVICE: value}}
    else:
        source += '["' + _SERVICE + '"]'
        row = {"key": value}
    raw = _page("key:" + source, row, "", labels=op + _SERVICE)
    _expect(raw, (value is not None) == (not op))


def test_omitted_label_never_proves_absence_and_set_members_are_not_presence_tests():
    _expect(_page("key:.metadata.name", {"key": "red"}, "", labels=_SERVICE), True)
    _expect(
        _page('key:.metadata.labels["backend"]', {"key": None}, "", labels="app in (frontend,backend,worker)"),
        True,
    )
