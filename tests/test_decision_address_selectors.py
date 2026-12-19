"""Compact EndpointSlice queries are evidence boundaries outside the demo workload too."""

import json

import pytest
from test_decision_drift_scope import _check, _slices, examples

from triage import decision_drift as drift
from triage import endpoint_retry, query_preflight, tool_evidence


def _probe(missing=(), namespace="payments", *, anonymous=False):
    item = _slices(namespace, bad=True)
    _, args, body = item
    if anonymous:
        args["label_selector"] = body["scope"]["label_selector"] = None
    for k in missing:
        assert args.pop(k) is None
    return item


@pytest.mark.parametrize(
    "missing", [("field_selector",), ("label_selector",), ("field_selector", "label_selector")]
)
@pytest.mark.parametrize("compact_before,compact_after", [(True, False), (False, True), (True, True)])
def test_only_observation_accepts_omitted_nulls_on_each_side(missing, compact_before, compact_after):
    h = examples._prefix(
        [_probe(missing if compact_before else (), anonymous=True)],
        [_probe(missing if compact_after else (), anonymous=True)],
    )
    view = _check(h)
    assert (
        drift.first_verified(view)
        == drift._completed_actions(h[:4], 1)
        == [{"kind": "address_index", "turn": 1, "issued": 1, "verified_from": 2, "verified_by": "reply"}]
    )
    assert [e["prior"] for e in view["events"]] == [[1]]
    assert not view["first_preview"]
    for n, compact in enumerate((compact_before, compact_after), 1):
        req = h[2 * n]["tool_calls"][0]
        assert query_preflight.risk(req, n, n) is None
        assert (endpoint_retry._request(req, n, n) is None) == compact
        assert {k for k in missing if k not in json.loads(req["function"]["arguments"])} == (
            set(missing) if compact else set()
        )


@pytest.mark.parametrize(
    "damage", ["cut", "echo", "bare", "meta", "version", "missing", "empty", "selector", "namespace", "id"]
)
def test_ambiguous_middle_cannot_borrow_a_previous_successful_verification(damage):
    item = _probe(("field_selector",))
    scope = item[2]["scope"]
    if damage == "version":
        scope["api_version"] = "v1"
    elif damage == "missing":
        del scope["field_selector"]
    elif damage in ("empty", "selector"):
        scope["field_selector"] = "" if damage == "empty" else "metadata.name=private"
    elif damage == "namespace":
        scope["namespace"] = "other"
    h = examples._prefix([_probe()], [item], [_slices()])
    r = h[5]
    if damage == "cut":
        r["content"] = "truncated"
    elif damage == "echo":
        r["content"] = r["content"].replace("payments", "other", 1)
    elif damage == "bare":
        r["content"] = json.dumps(item[2])
    elif damage == "meta":
        r["content"] = r["content"].split(tool_evidence._END)[1]
    elif damage == "id":
        r["content"] = r["content"].replace("call_pay_2", "call_pay_1")
    view = _check(h)
    assert [e["issued"] for e in drift.first_verified(view)] == [1]
    assert not any(e["turn"] == 3 for e in view["events"])
    assert not any(e["issued"] == 2 and e["stage"] == "reply" for e in view.get("address_checks", ()))
    # The second *decision* repeated #1 before its own reply existed.
    # Its broken receipt must not allow the third to borrow #1.
    [second] = drift._completed_actions(h[:6], 2)
    assert (second["kind"], second["prior"], second["verified_by"]) == (
        "repeated_address_access",
        [1],
        "draft",
    )


@pytest.mark.parametrize("reverse", [True, False])
def test_earlier_and_later_compact_errors_can_be_separated_by_unrelated_read(reverse):
    h = examples._prefix(
        [_probe()], [_probe(("field_selector",)), _probe(("field_selector",), "other")], [_slices()]
    )
    if reverse:
        h[5:7] = reversed(h[5:7])
    view = _check(h)
    assert [(e["issued"], e["prior"]) for e in view["events"]] == [(2, [1]), (4, [2])]
    assert {r["issued"] for r in view["address_checks"] if r.get("state") == "exact"} == {1, 2, 3}
    assert "other" not in json.dumps(view)


@pytest.mark.parametrize("key", ["namespace", "kind", "jq_expr"])
def test_no_guesses_for_missing_required_fields(key):
    item = _probe(("field_selector",))
    del item[1][key]
    h = examples._prefix([item], [examples._pods()])
    assert not _check(h).get("address_checks")
