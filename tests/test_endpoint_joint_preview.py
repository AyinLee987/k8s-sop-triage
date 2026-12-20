"""Joint layout is optional and starts from the verified current reply, never a later correction."""

from copy import deepcopy

import pytest
from test_endpoint_query import BAD_IP, IP, query
from test_tool_coach_query import _prefix

from scripts import endpoint_joint_controls as lab
from triage import endpoint_query, endpoint_slice_preview, tool_coach


def _read(messages):
    saved = deepcopy(messages)
    output = endpoint_slice_preview.joint_at_decision(messages)
    assert messages == saved
    assert all(word not in repr(output) for word in (".metadata", "jq_expr", ".ip", "boutique", "private"))
    return output


def _error(expr):
    return query(expr, err=BAD_IP)


@pytest.mark.parametrize("expr", lab.TEMPLATES)
@pytest.mark.parametrize("wrapped", [True, False])
@pytest.mark.parametrize("predicate", ["", 'select(.metadata.name=="demo") | '])
def test_preserve_selector_member_provenance_and_current_default(expr, wrapped, predicate):
    value = expr.replace(".items[] | ", ".items[] | " + predicate)
    if wrapped:
        value = "[" + value + "]"
    page = _prefix([_error(value)])
    old = tool_coach.advise(page)
    assert not endpoint_slice_preview.at_decision(page)
    (view,) = _read(page)
    assert view.summary["decision"] == "preview" and view.summary["added_name"] == (expr == lab.RECORD)
    assert tool_coach.advise(page)[0].params == old[0].params and old[0].params != view.params
    assert {k: v for k, v in view.params.items() if k != "jq_expr"} == {
        k: v for k, v in old[0].params.items() if k != "jq_expr"
    }
    text = view.params["jq_expr"]
    assert predicate in text and ".ip" not in text and ".metadata.name" in text
    shape = endpoint_query._projection(text)
    assert shape.wrapped == wrapped and shape.endpoint_key and not shape.port_key
    assert shape.slice_access == ("guarded" if expr == lab.NUMBER else "plain")
    assert lab.targets(text) == lab.targets(expr)


@pytest.mark.parametrize(
    "expr",
    [
        lab.NUMBER.replace("addresses:", "ready:"),
        lab.NUMBER.replace("addresses:", "opaque:"),
        lab.NUMBER.replace("endpoints:", "ready:"),
        lab.NUMBER.replace(".ports[]?", ".ports[]"),
        lab.NUMBER.replace(".port]", "{port}]"),
        lab.NUMBER.replace("name:.metadata.name", "ports:.metadata.name"),
        lab.NUMBER.replace("name:.metadata.name", "top:.ports"),
        lab.NUMBER.replace(".addresses[]?", ".addresses[]"),
        lab.NUMBER.replace("name:.metadata.name", "PORTS:.metadata.name"),
        lab.NUMBER.replace("conditions:", "port:"),
        lab.RECORD.replace("svc:", "sliceName:"),
        lab.RECORD.replace("svc:", "SLICENAME:"),
        lab.RECORD.replace("port:.ports", "ports"),
        IP,
    ],
)
def test_unsafe_or_outside_supported_layout(expr):
    assert not any(v.params for v in _read(_prefix([_error(expr)])))


@pytest.mark.parametrize("expr", lab.TEMPLATES)
def test_rejected_without_fresh_evidence_and_when_already_issued(expr):
    with_error = _prefix([_error(expr)])
    (view,) = _read(with_error)
    candidate = view.params["jq_expr"]
    for known in (candidate, candidate.replace(" | ", "|")):
        (hold,) = _read(_prefix([query(known)], [_error(expr)]))
        assert hold.summary["decision"] == "already_issued" and hold.params is None
    bad = deepcopy(with_error)
    bad[-1]["tool_call_id"] = "different"
    assert not _read(bad)
    assert not _read(_prefix([_error(expr)], [query(candidate)]))
    assert not _read(_prefix([query(expr)]))
    assert not _read(_prefix([query(expr, err=BAD_IP, version="v1")]))
    assert not _read(with_error[:-1])
    peers = _read(_prefix([_error(expr), _error(expr)]))
    assert [p.summary["decision"] for p in peers] == ["shared", "shared"]
    prior = _prefix([query(IP)], [_error(expr)])
    prior.pop(3)
    (pending,) = _read(prior)
    assert pending.params is None and pending.summary["decision"] == "incomplete_batch"


@pytest.mark.parametrize("expr", lab.TEMPLATES)
@pytest.mark.parametrize("state", lab.STATES)
def test_counterfactual_needs_a_new_page(expr, state):
    from triage import endpoint_progress

    original = _prefix([_error(expr)])
    (draft,) = _read(original)
    assert endpoint_progress.at_decision(original)[0]["coverage"] == "none"
    revised = draft.params["jq_expr"]
    rows = []
    for item in lab.synthetic(state, False)["items"]:
        ports = item.get("ports")
        if expr == lab.NUMBER:
            rows.append(
                {
                    "name": item["metadata"]["name"],
                    "endpoints": item["endpoints"],
                    "ports": [p["port"] for p in ports] if ports is not None else None,
                }
            )
        else:
            rows.append(
                {
                    "svc": "synthetic",
                    "sliceName": item["metadata"]["name"],
                    "port": ports,
                    "ep": [
                        {"addrs": m["addresses"], "ready": m["conditions"]["ready"]}
                        for m in item["endpoints"]
                    ],
                }
            )
    messages = _prefix([_error(expr)], [query(revised, rows)])
    (change,) = endpoint_progress.at_decision(messages)
    sufficient = state in {"full", "no_members"}
    assert change["coverage"] == ("single_page" if sufficient else "partial")
    assert change["new_pages"] == [2]
    assert change["pages"][0]["fields"] == (list(lab.targets(expr)) if sufficient else ["addresses"])
    assert not _read(messages)


@pytest.mark.parametrize("together", [True, False])
@pytest.mark.parametrize("expr", lab.TEMPLATES)
def test_original_binding_vetoes_without_reinterpreting_an_old_reply(expr, together):
    select = '.items[] | select(.metadata.name=="demo") | '
    expr = expr.replace(".items[] | ", select)
    (advice,) = tool_coach.advise(_prefix([_error(expr)]))
    prior = advice.params["jq_expr"].replace(" | ", "|")
    for earlier, decision in ((prior, "review_original"), (prior.replace("demo", "other"), "preview")):
        old = query(earlier)
        turns = ([old, _error(expr)],) if together else ([old], [_error(expr)])
        (result,) = _read(_prefix(*turns))
        assert result.summary["decision"] == decision
        assert (result.params is None) == (decision != "preview")


@pytest.mark.parametrize("optional", ["", "?"])
def test_ordinary_number_layout_vetoes_with_either_iterator(optional):
    (draft,) = _read(_prefix([_error(lab.NUMBER)]))
    raw = draft.params["jq_expr"].replace("if (.ports == null) then (null) else ", "").replace(" end}", "}")
    raw = raw.replace(".ports[]", ".ports[]" + optional).replace(" | ", "|")
    assert "then" not in raw and ".ports[]" in raw
    (held,) = _read(_prefix([query(raw), _error(lab.NUMBER)]))
    assert held.params is None and held.summary["decision"] == "already_issued"


@pytest.mark.parametrize("reverse", [True, False])
def test_parallel_ordinary_error_keeps_the_legacy_offer_only(reverse):
    from test_endpoint_query import ITERATE

    other = lab.NUMBER.replace(".ip]", "]").replace(".ports[]?", ".ports[]")
    batch = [_error(lab.NUMBER), query(other, err=ITERATE)]
    if reverse:
        batch.reverse()
    messages = _prefix(batch)
    (legacy,) = endpoint_slice_preview.at_decision(messages)
    (held,) = _read(messages)
    assert legacy.params and held.params is None and held.summary["decision"] == "shared"
