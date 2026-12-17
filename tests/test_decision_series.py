"""Use arithmetic already printed in the answer without repeating its private content."""

import json
from copy import deepcopy

import pytest
from test_decision_preview_observer import _model, _walk
from test_decision_previews import _check, _run
from test_series_edit import CAUSE, EXACT, PRIVATE, REPLACEMENT, ROW, VALUES, root

from triage import decision_series, trajectory


def _pending(*roots, frame=False, escaped=False):
    body = json.dumps({"root_causes": roots, "explanation": PRIVATE}, ensure_ascii=escaped, indent=2)
    if frame:
        body = "  🧾 private 157ms\r\n```json\r\n" + body.replace("\n", "\r\n") + "\r\n```  "
    return {"role": "assistant", "content": body}


def _history():
    return [{"role": "user", "content": "private"}]


@pytest.mark.parametrize("frame", [True, False])
@pytest.mark.parametrize("escaped", [True, False])
@pytest.mark.parametrize("cause", [CAUSE, "延迟 138–224ms"])
def test_exact_recalculation_changes_only_reported_value_and_its_scope(frame, escaped, cause):
    tail = "，用户侧下单中位 157ms。"
    pending = _pending(
        root(evidence=[]), root(cause=cause, explains=EXACT + tail), frame=frame, escaped=escaped
    )
    before = deepcopy(pending)
    result = decision_series.preview(pending)
    assert before == pending and PRIVATE not in repr(result) and "private" not in repr(result)
    assert result and result.summary["has_preamble"] == frame
    view = result.summary
    assert view["count"] == 7 and view["rank"] == 4
    assert view["reported_ms"] == 157 and view["median_ms"] == 173
    assert view["field"] == "root_causes.1.explains" and view["basis"] == "root_causes.1.evidence.1"
    assert view["approximate_cause"] == (cause == CAUSE)
    expected = trajectory.parse_report({"result": pending["content"]})
    expected["root_causes"][1]["explains"] = REPLACEMENT + tail
    assert trajectory.parse_report({"result": result.content}) == expected
    old = pending["content"].encode()
    new = result.content.encode()
    span = view["span"]
    i = span["start_byte"]
    assert old[:i] == new[:i] and old[i + span["removed_bytes"] :] == new[i + span["inserted_bytes"] :]
    assert decision_series.preview({"role": "assistant", "content": result.content}) is None


@pytest.mark.parametrize(
    "damage",
    [
        "approx",
        "missing",
        "count",
        "ties_ok",
        "other_sample",
        "wrong_range",
        "double",
        "second_exact",
        "annotation",
        "signature",
        "refusal",
        "tool",
        "pending",
        "repeat",
        "tail",
        "reasoning",
    ],
)
def test_do_not_expand_an_uncertain_claim_or_leave_an_equally_exact_value(damage):
    item = root()
    if damage == "approx":
        item["explains"] = "实测中位约157ms"
    if damage == "missing":
        item["evidence"] = [PRIVATE, ROW.replace("173/", "")]
    if damage == "count":
        item["evidence"] = [ROW.replace("7 单", "6 单")]
    if damage == "ties_ok":
        item["evidence"] = [ROW.replace("173/", "157/")]
    if damage == "other_sample":
        item["evidence"] = [ROW, ROW]
    if damage == "wrong_range":
        item["cause"] = CAUSE.replace("224", "223")
    if damage == "second_exact":
        item["cause"] = CAUSE.replace("~", "")
    if damage == "annotation":
        item["evidence"].append("这个清单并不完整")
    if damage == "reasoning":
        item["evidence"] = []
    pending = _pending(item, root() if damage == "double" else root(evidence=[]), frame=True)
    if damage == "signature":
        pending["thought_signature"] = "private"
    if damage == "refusal":
        pending["provider_specific_fields"] = {"refusal": "private"}
    if damage == "tool":
        pending["tool_calls"] = [{}]
    if damage == "pending":
        pending["pending_approval"] = True
    if damage == "repeat":
        pending["content"] += "\n" + pending["content"]
    if damage == "tail":
        pending["content"] += "\n撤回"
    if damage == "reasoning":
        pending["reasoning_content"] = _pending(root())["content"]
    assert not decision_series.preview(pending)


@pytest.mark.parametrize("scope", ["answer", "fields", "all"])
def test_evidence_check_is_independent_of_a_user_prompt_and_disappears_on_next_choice(scope):
    rows = [*_history(), _pending(root(), frame=True)]
    assert "sample_check" not in _check(rows, scope=scope)
    evidence = _check(rows, scope=scope, evidence=True)
    assert evidence["sample_check"]["turn"] == 1 and not evidence["answer"]
    actor, alerts = _walk(rows, scope, evidence=True)
    assert not alerts and actor.sample_check == evidence["sample_check"]
    stale = _model(rows[-1])
    assert actor.choose([], stale, compacted=False, tools=None) is stale
    assert actor.sample_check is None


def test_cli_only_returns_the_rank_and_fields_even_when_there_is_no_other_preview():
    data = json.dumps([*_history(), _pending(root(), frame=True)]).encode()
    note = json.loads(_run(data, "--json", "--evidence").stdout)
    assert note["selected"] == note["answers"] == 0
    (sample,) = note["sample_checks"]
    assert sample["run"] is None and sample["median_ms"] == 173
    text = _run(data, "--evidence").stdout.decode("utf8")
    assert REPLACEMENT in text and "第 4 个" in text and "近似值" in text and "前文" in text
    assert all(token not in repr(note) + text for token in (VALUES, "private", PRIVATE, "checkoutservice"))
    assert REPLACEMENT not in _run(data).stdout.decode("utf8")
