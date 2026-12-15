"""Source checks for a refusal and its successful controls on synthetic Holmes pages."""

import json

import pytest
from test_failure_timing import card, ok
from test_symptom_scope import fixture
from test_visible_failures import POD, logs, record

from triage import failure_timing, frontend_failures, symptom_scope, visible_failures
from triage.log_preview import split_output
from triage.trajectory import review

PREFIX = f"{POD}/server: "
META = {"tool_name": "fetch_pod_logs", "tool_call_id": "internal-call-0"}


def sample():
    error, done = card()
    return [{**error, "severity": "error"}, done, ok(11)]


def inspect(*pages):
    raw = record(*([page] for page in pages), obj="frontend")
    example = fixture(True)[0]
    raw["messages"][:0] = example["messages"]
    raw["result"] = raw["messages"][-1]["content"] = example["result"]
    trace = review(raw)
    facts = frontend_failures.evidence(raw, trace["events"])
    scope = symptom_scope.inspect(raw, trace, facts)
    return facts, failure_timing.inspect(raw, trace, scope), visible_failures.inspect(raw, trace)


@pytest.mark.parametrize("bare", [False, True])
def test_exact_pod_prefix_and_legacy_bare_page_have_the_same_individual_facts(bare):
    params, text = logs(*(PREFIX + json.dumps(row) for row in sample()), omitted=3)
    if bare:
        text = split_output(text)[0]
    else:
        text = (
            f"Params used for the tool call: {json.dumps(params)}. The tool call output follows on the next line.\n"
            f"tool_call_metadata={json.dumps(META)}\n{text}"
        ).replace("\n", "\r\n")
    facts, view, counts = inspect((params, text))
    assert [f["kind"] for f in facts] == ["card_rejection"]
    assert view["draft"] and view["checkout"]["count"] == 1
    # Bare pages do not supply coverage counts.
    assert [c["paired_errors"] for c in counts] == ([] if bare else [1])


def test_wrong_call_or_parameter_echo_cannot_supply_a_refusal_even_without_footer():
    params, text = logs(*sample())
    wrong = f"tool_call_metadata={json.dumps({**META, 'tool_call_id': 'different'})}\n"
    echo = (
        f"Params used for the tool call: {json.dumps(dict(params, pod_name='frontend-other'))}. "
        f"The tool call output follows on the next line.\ntool_call_metadata={json.dumps(META)}\n"
    )
    for body in (text, split_output(text)[0]):
        for prefix in (wrong, echo):
            assert inspect((params, prefix + body)) == ([], None, [])


@pytest.mark.parametrize(
    "change", [{"pod": "frontend-other"}, {"pod_name": "frontend-other"}, {"namespace": "elsewhere"}]
)
def test_explicit_foreign_source_on_either_side_cannot_support_same_pod_draft(change):
    error, done, success = sample()
    assert inspect(logs({**error, **change}, done, success)) == ([], None, [])
    facts, view, _ = inspect(logs(error, done), logs({**success, **change}))
    assert facts and view["checkout"]["count"] == 0 and not view["draft"]


def test_wrong_prefix_does_not_supply_success_but_exact_prefix_can_disprove_refusal():
    error, done, success = sample()
    for prefix in ("frontend-other/server: ", f"{POD}/sidecar: "):
        _, view, _ = inspect(logs(error, done, prefix + json.dumps(success)))
        assert not view["checkout"]["count"] and not view["draft"]
    contradiction = PREFIX + json.dumps({**error, "error": "deadline"})
    assert inspect(logs(error, done, success, contradiction)) == ([], None, [])


@pytest.mark.parametrize("kind", ["request complete", "request error"])
def test_ambiguous_success_conflict_preserves_both_source_pages_and_blocks_draft(kind):
    error, done, success = sample()
    row = {**success, "message": kind}
    conflict = PREFIX + '{"http.resp.status":500,' + json.dumps(row)[1:]
    facts, view, _ = inspect(logs(error, done, success), logs(conflict))
    assert facts and not view["draft"] and view["visible_from"] == 3
    controls = view["checkout"]
    assert controls["count"] == 0 and controls["missing"] == 1
    assert [p["call"] for p in controls["conflict_pages"]] == [1, 2]


def test_strict_json_disqualifies_bad_refusal_but_nested_ids_do_not_taint_unrelated_controls():
    error, done, success = sample()
    assert inspect(logs({**error, "value": float("nan")}, done, success)) == ([], None, [])
    unrelated = '{"x":1,"x":2,"nested":' + json.dumps(success) + "}"
    assert inspect(logs(error, done, success, unrelated))[1]["draft"]
