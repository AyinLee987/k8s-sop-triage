"""Recheck an independently supplied EndpointSlice draft. All observations are synthetic."""

import json
from copy import deepcopy

import pytest
from test_endpoint_dispatch import CORRECT, FIRST, MEMBERS, SECOND, _bad, _filtered
from test_endpoint_query import query
from test_table_dispatch import _prefix

from triage import drift_revision


def _review(h, expr, *, number=2, change=None):
    fn = h[-1]["tool_calls"][0]["function"]
    params = json.loads(fn["arguments"])
    params["jq_expr"] = expr
    if change:
        change(params)
    # Allow re-encoding the outer JSON only.
    replacement = {**fn, "arguments": json.dumps(dict(reversed(params.items())), indent=2)}
    snapshot = deepcopy((h, replacement))
    report = drift_revision.compare(h, compacted=False, issued=number, replacement=replacement)
    assert snapshot == (h, replacement)
    assert all(w not in repr(report) for w in ("jq_expr", "private", "boutique", "edge-x", "conditions."))
    return report


@pytest.mark.parametrize("expr", [SECOND, MEMBERS, "[" + MEMBERS + "]", SECOND.replace(".ip", " .ip ")])
def test_only_verified_lossless_access_change_can_resolve_the_projection(expr):
    h = _prefix([_bad()], [query(expr)])
    out = _review(h, expr.replace(".ip", ""))
    assert out["state"] == "compared" and out["verified_edit"] == "drop_ip"
    assert out["before"] == ["repeated_address_access"] and not out["after"]
    assert not out["confirm"] and not out["changes"] and not out["peers_changed"]


@pytest.mark.parametrize(
    "edited",
    [
        MEMBERS.replace(",p:[.ports[]?|.port]", ""),
        MEMBERS.replace("ports[]?", "ports[]"),
        MEMBERS.replace(".conditions.ready", ".conditions.serving"),
        MEMBERS.replace("{a:", "{ready:"),
        MEMBERS.replace("ready:.conditions.ready", "status:.conditions.ready"),
        MEMBERS.replace("endpoints[]?", "endpoints[]"),
        MEMBERS.replace(".addresses[]", ".addresses[0]"),
        "[" + MEMBERS + "]",
    ],
)
def test_losing_a_port_or_changing_ready_is_not_just_an_address_fix(edited):
    h = _prefix([_bad()], [query(MEMBERS)])
    out = _review(h, edited.replace(".ip", ""))
    assert out["state"] == "partial" and "projection" in out["confirm"]
    assert "verified_edit" not in out


def test_checked_filter_literal_must_survive_byte_for_byte():
    scope = "edge-x"
    h = _prefix([_bad(_filtered(FIRST, scope))], [query(_filtered(SECOND, scope))])
    kept = _review(h, _filtered(CORRECT, scope))
    changed = _review(h, _filtered(CORRECT, "edge-y"))
    assert kept["verified_edit"] == "drop_ip"
    assert changed["state"] == "partial" and "verified_edit" not in changed


@pytest.mark.parametrize(
    "change",
    [
        lambda p: p.pop("label_selector"),
        lambda p: p.update(field_selector="metadata.name=edge-x"),
        lambda p: p.update(namespace="different"),
        lambda p: p.update(label_selector="team=green"),
    ],
)
def test_raw_selector_presence_and_scope_are_not_normalized_away(change):
    h = _prefix([_bad()], [query(SECOND)])
    result = _review(h, CORRECT, change=change)
    assert result["state"] == "partial" and "verified_edit" not in result


def test_an_unconfirmed_first_draft_is_not_an_evidenced_correction():
    report = _review(_prefix([query(SECOND)]), CORRECT, number=1)
    assert report["state"] == "partial" and not report["before"] and not report["after"]
    assert "verified_edit" not in report


def test_existing_parallel_duplicate_does_not_qualify():
    report = _review(_prefix([_bad()], [query(SECOND), query(CORRECT)]), CORRECT)
    assert report["state"] == "partial" and "verified_edit" not in report
