"""Fixed response bodies and independent terminal checks, without executing a query."""

import json
from copy import deepcopy
from types import SimpleNamespace

import pytest
from test_endpoint_overlap_review import _exchange
from test_service_targets_controls import _synthetic

from scripts import decision_service_recovery as lab
from triage import decision_pair, dispatch_draft

_NAME = "cartservice"


def _record(name, fixture, label, adopt):
    args = lab._fixed(name, label, adopt)
    kind = args["kind"]
    body = json.loads(_synthetic(name, kind, fixture[kind])[2]["result"]["data"])
    if label == "address" or (label == "retry" and not adopt):
        body.update(stderr=lab._DIAGNOSTIC, results=[], total_items_processed=0, matches_found=0)
    request, reply, client = _exchange(args, body, label)
    return request["tool_calls"][0], reply, client


def _arm(ctx, name, fixture, reverse, policy):
    adopt = policy == "fields"
    records = {label: _record(name, fixture, label, adopt) for label in ("service", "address", "retry")}
    first, pending = lab._inputs(name, False)
    first_two = [records[k][1] for k in ("service", "address")]
    history = [first, *(first_two[::-1] if reverse else first_two)]
    (match,) = decision_pair.inspect(history)["matches"]
    assert match["issued"] == 2 and match["support"] == "specific" and match["diagnostic"] == "jq_index"
    before = deepcopy(history)
    assert not json.loads(lab._answer(name, history))["evidence"]["slice"]
    draft = dispatch_draft.prepare([*history, pending], projections_only=True, static_checks=True)
    assert draft.state == "ready" and history == before
    assert draft.positions == (1,) and draft.message == lab._inputs(name, True)[1]
    history.extend([draft.message if adopt else pending, records["retry"][1]])
    last = decision_pair.inspect(history)
    assert last["state"] == "reviewed" and bool(last["matches"]) is not adopt
    return json.loads(lab._answer(name, history)), records


@pytest.mark.parametrize("name", tuple(lab.control._PORTS))
def test_one_existing_read_can_change_two_of_seven_configuration_judgments(name, monkeypatch):
    monkeypatch.setattr(lab, "_arm", _arm)
    data = lab._run(None, (name,))
    before, after = (data["per_schedule"][p] for p in lab._ARMS)
    for counts in (before, after):
        assert counts["page_reads"] == counts["requests"] == 21
        assert counts["service_port_difference"] == counts["selector_difference"] == 1
    assert (before["review"], after["review"]) == (5, 3)
    assert (before["matched"], after["matched"]) == (0, 1)
    assert (before["slice_port_difference"], after["slice_port_difference"]) == (0, 1)
    assert (before["edits"], after["edits"]) == (0, 7)
    assert before["argument_bytes"] - after["argument_bytes"] == 21


@pytest.mark.parametrize("mode", ["unknown_ready", "unknown_wrong_port", "unready_wrong_port"])
def test_obtaining_rows_never_supplies_the_missing_positive_ready_condition(mode):
    answer, _ = _arm(None, _NAME, lab._fixture(_NAME, mode), False, "fields")
    assert answer == {"service": _NAME, "configuration": "review", "evidence": {"service": [1], "slice": [3]}}


@pytest.mark.parametrize(
    "change", ["cross_service", "wrong_call", "wrong_answer", "earlier_body", "extra", "bool"]
)
def test_reject_misattributed_observations_after_the_pair_is_frozen(change):
    results = {p: _arm(None, _NAME, lab._fixture(_NAME, "slice_port"), True, p) for p in lab._ARMS}
    answer, records = results["fields"]
    if change == "cross_service":
        answer["service"] = "other"
    elif change == "wrong_call":
        answer["evidence"]["slice"] = [2]
    elif change == "wrong_answer":
        answer["configuration"] = "matched"
    elif change == "earlier_body":
        records["address"][1]["content"] += " "
    elif change == "bool":
        answer["evidence"]["service"] = [True]
    else:
        answer["extra"] = "private"
    with pytest.raises(ValueError):
        lab._check(_NAME, "slice_port", results)


@pytest.mark.parametrize("key", ["jq_expr", "namespace", "label_selector", "kind", "extra"])
def test_only_exactly_allowed_fixtures_can_reach_the_interpreter(key, monkeypatch):
    def forbidden(*args, **kwargs):
        pytest.fail("unexpected dispatch")

    monkeypatch.setattr(lab.control.paged, "_capture", forbidden)
    params = lab.control.queries._compact(lab._fixed(_NAME, "retry", True))
    params[key] = "unexpected"
    with pytest.raises(ValueError):
        lab._reply(SimpleNamespace(), {}, _NAME, "retry", params, True)
