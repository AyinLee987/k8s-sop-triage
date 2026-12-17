"""A name chosen for an output slot does not attest readiness."""

import pytest
from test_endpoint_query import BAD_IP, IP, query
from test_endpoint_retry import BOTH
from test_tool_followup_ports import _proposal, _response
from test_tool_localization_query import _raw

from triage import endpoint_groups, tool_checklist, tool_followup


def _checked(raw, expected, *, earlier=False):
    (group,) = endpoint_groups.inspect(raw)["groups"]
    (old,) = tool_followup.audit(raw)["rows"]
    if expected is None:
        assert group["pages"] == [] and old["status"] == "unseen"
        return
    (page,) = group["pages"]
    assert page["ready_label"] is expected
    assert ("ready 别名" in endpoint_groups.markdown({"state": "ready", "groups": [group]})) == expected
    if earlier:
        assert not old["followups"]
    else:
        (item,) = old["followups"]
        assert item["ready_label"] is expected
        assert ("ready 别名" in tool_checklist.markdown(tool_checklist.inspect(raw))) == expected


@pytest.mark.parametrize("earlier", [False, True])
@pytest.mark.parametrize("alias", ["ready", "Ready", "READY", "addresses"])
@pytest.mark.parametrize("nested", [False, True])
def test_direct_and_nested_address_aliases(earlier, alias, nested):
    if nested:
        expr = ".items[]|{m:[.endpoints[]?|{" + alias + ":.addresses}]}"
        row = {"m": [{alias: ["a"]}]}
    else:
        expr = ".items[]|{" + alias + ":[.endpoints[]?.addresses[]?]}"
        row = {alias: ["a"]}
    calls = [[query(IP, err=BAD_IP)], [query(expr, [row])]]
    _checked(_raw(*(calls[::-1] if earlier else calls)), alias.lower() == "ready", earlier=earlier)


@pytest.mark.parametrize(
    "extra,cell",
    [("ready:.conditions.ready", True), ("ready:.conditions.ready", False), ("ready:.conditions.ready", None)],
)
def test_genuine_readiness_field_is_not_an_address_alias(extra, cell):
    expr = ".items[]|{m:[.endpoints[]?|{a:.addresses," + extra + "}]}"
    _checked(_raw([query(IP, err=BAD_IP)], [query(expr, [{"m": [{"a": ["a"], "ready": cell}]}])]), False)


@pytest.mark.parametrize("second", [True, False, None, 1, "true"])
@pytest.mark.parametrize("whole", [True, False])
def test_repeated_readiness_source_must_agree_within_member(whole, second):
    path = ".conditions" if whole else ".conditions.ready"
    expr = ".items[]|{m:[.endpoints[]?|{a:.addresses,r:.conditions.ready,other:" + path + "}]}"
    cell = {"ready": second} if whole else second
    row = {"m": [{"a": ["a"], "r": True, "other": cell}]}
    _checked(_raw([query(IP, err=BAD_IP)], [query(expr, [row])]), False if second is True else None)


@pytest.mark.parametrize("alias_port", [True, False])
def test_special_binding_uses_original_nested_paths(alias_port):
    expr = (
        BOTH.replace("p:.ports", "p:[.ports[]?|{Ready:.port}]") if alias_port else BOTH.replace("a:", "Ready:")
    )
    original, edit = _proposal(expr, BAD_IP)
    member = {"a": ["a"], "p": [{"Ready": 8080}]} if alias_port else {"Ready": ["a"], "p": [{"port": 8080}]}
    _checked(_raw([original], [_response(edit, [{"members": [member]}])]), True)
