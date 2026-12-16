"""First-use query warnings have no prior or implied execution result."""

import json
from copy import deepcopy

import pytest
from test_dispatch_recheck import _LABEL as _SELECTOR
from test_dispatch_review_cli import _invoke, _json, _turns
from test_dispatch_review_mixed import _other
from test_endpoint_dispatch import CORRECT, MEMBERS, SECOND, _bad, _filtered
from test_endpoint_query import IP, query
from test_table_columns import (
    _LABEL,
    _LABEL_OK,
    _NAME,
    _PORT,
    _REPAIRED,
    _SECOND,
    _SERVICES,
    _service,
    _table,
)
from test_table_dispatch import _prefix, _reduced
from test_table_literals import table
from test_tool_localization_query import _raw

from triage import dispatch_draft, dispatch_review


def _check(prefix):
    before = deepcopy(prefix)
    review = dispatch_review.plan(prefix, static_checks=True)
    assert before == prefix and review.state == "ready"
    safe = repr(review) + json.dumps(review.summary(), ensure_ascii=False)
    for marker in ("private-", _SELECTOR, "SYNTH_1", "BIND_9", "PORT_27", ".endpoints", "jq_expr", ".spec."):
        assert marker not in safe
    assert len({n.summary["position"] for n in review.items}) == len(review.items)
    return review.items


@pytest.mark.parametrize("reverse", [False, True])
def test_independent_risks_in_a_single_unsent_batch_have_no_controls(reverse):
    requests = [
        _service(pattern="private-text"),
        query(MEMBERS),
        _other(),
        _table("endpointslices", f"{_LABEL},{_NAME}"),
        table(field="null", label="null", pattern="null"),
        query(IP),
    ]
    reasons = [
        "service_columns",
        "address_index",
        None,
        "service_label",
        "literal_field_selector",
        "address_index",
    ]
    if reverse:
        requests.reverse()
        reasons.reverse()
    prefix = _prefix(requests)
    assert not dispatch_review.plan(prefix).items
    rows = _check(prefix)
    assert [n.summary["reason"] for n in rows] == [k for k in reasons if k]
    for n in rows:
        row = n.summary
        assert row["issued"] == row["position"] and reasons[row["position"] - 1] == row["reason"]
        assert not row["prior"] and row["category"] == "query_static"
        assert n.params is None and row["action"] == "verify"
    assert dispatch_draft.prepare(prefix, static_checks=True) == dispatch_draft.Draft("unchanged")


@pytest.mark.parametrize(
    "item",
    [
        query(IP, kind="endpoints"),
        query(_filtered(CORRECT, ".addresses[].ip")),
        query(SECOND + " | unsupported"),
        query(SECOND.replace(".ip", ".ip?")),
        query(SECOND.replace("peers:", "peers:.metadata.name,peers:")),
        table(label="null", pattern="null"),
        table(field=None),
        table(field="metadata.name=null"),
        table(field="NULL"),
        table(field="null", namespace="outside"),
        _service(namespace="outside"),
        _table("services", _REPAIRED),
        _table("services", _PORT),
        _table("services", _SERVICES + "," + _NAME),
        _table("services", _SERVICES + ",X:" + ".x" * 2048),
        _table("endpointslices", _LABEL_OK),
        _table("deployments", _SECOND),
        _table("pods", _LABEL),
    ],
)
def test_unknown_shapes_literals_and_data_dependent_indices_are_left_alone(item):
    assert not _check(_prefix([item]))


@pytest.mark.parametrize("key", ["missing", "nonstring", "duplicate", "extra"])
def test_ambiguous_parameter_objects_are_never_completed_for_static_checks(key):
    prefix = _prefix([_service()])
    fn = prefix[-1]["tool_calls"][0]["function"]
    data = json.loads(fn["arguments"])
    if key == "missing":
        del data["filter_pattern"]
    elif key == "nonstring":
        data["field_selector"] = False
    elif key == "extra":
        data["extra"] = "null"
    fn["arguments"] = json.dumps(data)
    if key == "duplicate":
        fn["arguments"] = fn["arguments"].replace("{", '{"kind":"services",', 1)
    assert not _check(prefix)


@pytest.mark.parametrize("limited", [True, False])
def test_verified_projection_can_still_be_previewed_while_a_distinct_first_use_is_held(limited):
    prefix = _prefix([_bad()], [query(SECOND), _service()])
    original, added = _check(prefix)
    assert (original,) == dispatch_review.plan(prefix).items
    assert original.params is not None and original.summary["prior"] == [1]
    assert not added.summary["prior"] and added.params is None
    draft = dispatch_draft.prepare(prefix, static_checks=True, projections_only=limited)
    assert draft.state == "ready" and draft.positions == (1,)
    assert _check([*prefix[:-1], draft.message]) == (added,)


def test_selector_takes_precedence_over_a_projection_edit_that_cannot_fix_it():
    prefix = _prefix([_service(field="null")], [_reduced(field="null")])
    assert dispatch_draft.prepare(prefix).state == "ready"
    (static,) = _check(prefix)
    assert static.summary["reason"] == "literal_field_selector"
    assert not static.summary["prior"] and static.params is None
    assert dispatch_draft.prepare(prefix, static_checks=True).state == "unchanged"


def test_colliding_corrected_query_is_still_never_proposed():
    prefix = _prefix([_bad()], [query(SECOND), query(CORRECT)])
    assert not dispatch_review.plan(prefix).items
    (warning,) = _check(prefix)
    assert warning.summary["reason"] == "address_index" and warning.params is None


@pytest.mark.parametrize("item", [_service(label=_SELECTOR), table(label=_SELECTOR, field="null")])
def test_quoting_can_reveal_a_first_use_risk(item):
    prefix = _prefix([item])
    fn = prefix[-1]["tool_calls"][0]["function"]
    fn["arguments"] = fn["arguments"].replace(json.dumps(_SELECTOR), _SELECTOR)
    assert dispatch_draft.prepare(prefix).state == "ready"
    (warning,) = _check(prefix)
    assert warning.summary["category"] == "arguments" and warning.summary["reason"] == "check_repaired"
    assert warning.params is None and warning.summary["action"] == "verify"
    assert "预览" not in warning.summary["advice"]
    assert dispatch_draft.prepare(prefix, static_checks=True).state == "unchanged"


@pytest.mark.parametrize("value", [0, 1, None, "true", []])
def test_unknown_policy_never_silently_weakens_review(value):
    prefix = _prefix([_bad()], [query(SECOND)])
    assert dispatch_review.plan(prefix, static_checks=value).state == "invalid"
    assert dispatch_draft.prepare(prefix, static_checks=value).state == "invalid"


def test_static_cli_is_opt_in_and_blind_to_later_evidence(tmp_path):
    prefix = _prefix(_turns()[0])
    report = _json(tmp_path, prefix, "--static-checks", "--turn", "1")
    assert report["version"] == 2 and report["static_checks"] is True
    assert report["counts"]["previews"] == 0 and report["categories"] == {"query_static": 2}
    complete = _raw(*_turns())["messages"]
    for message in complete[len(prefix) :]:
        message["content"] = "private-future"
    assert _json(tmp_path, complete, "--static-checks", "--turn", "1") == report
    default = _json(tmp_path, prefix)
    assert default["version"] == 1 and not default["reviews"] and "static_checks" not in default
    output = _invoke(tmp_path, prefix, "--static-checks")
    assert output.returncode == 0 and "只能提示风险" in output.stdout.decode("utf8")
