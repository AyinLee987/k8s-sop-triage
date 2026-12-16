"""Synthetic dispatch snapshots only. No Holmes loader, shell, archive or executable is needed."""

import json
from copy import deepcopy
from unittest.mock import Mock

import pytest
from test_coach_feedback import _tag
from test_query_arguments_history import _control, _history, _messages
from test_trajectory_cost import SECRET

from scripts import query_argument_controls as controls
from triage import coach_feedback as feedback
from triage import query_arguments

LABELS = ("before", "repeat", "other_invalid", "exact", "changed_projection", "repeat_exact", "repeat_compact")


def _arms(kind="jq", *, second_hint=False):
    # Only the first request's semantics are under test. Every other row is a plain control.
    actions = [kind] + [_control(kind) for _ in LABELS[1:]]
    if second_hint:
        actions[1] = kind
    raw = _history(actions)
    plain = {}
    for i, label in enumerate(LABELS):
        request, shown = _messages(raw, i)
        client = raw["tool_calls"][i]
        shown["content"] = shown["content"].replace(request["id"], label)
        request["id"] = shown["tool_call_id"] = client["tool_call_id"] = label
        plain[label] = request, shown, client
    trial = deepcopy(plain)
    request, shown, client = trial["before"]
    note = feedback.hint(request, shown, mode=feedback.ARGUMENT_MODE)
    assert note and query_arguments.confirmed(request, shown, client)
    shown.update(_tag(shown, note))
    return plain, trial


def _reject(plain, trial):
    original = deepcopy((plain, trial))
    with pytest.raises(ValueError) as exc:
        controls._compare_dispatch(plain, trial)
    assert (plain, trial) == original and SECRET not in str(exc.value)


@pytest.mark.parametrize("kind", ["table", "jq"])
def test_only_the_first_hint_is_new_and_comparison_does_not_mutate_either_snapshot(kind):
    plain, trial = _arms(kind)
    original = deepcopy((plain, trial))
    assert controls._compare_dispatch(plain, trial) is None
    assert original == (plain, trial)


@pytest.mark.parametrize("damage", ["missing", "extra", "order", "swapped"])
@pytest.mark.parametrize("both", [False, True])
def test_matching_two_damaged_schedules_does_not_replace_the_fixed_label_order(damage, both):
    plain, trial = _arms()
    for arm in (plain, trial) if both else (trial,):
        if damage == "missing":
            del arm["repeat_exact"]
        elif damage == "extra":
            arm["additional"] = arm["repeat"]
        elif damage == "order":
            arm["exact"] = arm.pop("exact")
        else:
            arm["exact"], arm["changed_projection"] = arm["changed_projection"], arm["exact"]
    _reject(plain, trial)


@pytest.mark.parametrize("layer,field", [(0, "id"), (1, "tool_call_id"), (2, "tool_call_id")])
def test_matching_foreign_ids_still_disagree_with_the_slot(layer, field):
    plain, trial = _arms()
    for arm in plain, trial:
        arm["repeat_compact"][layer][field] = SECRET
    _reject(plain, trial)


@pytest.mark.parametrize("label", ["before", "repeat_exact"])
@pytest.mark.parametrize("part", [0, 1, 2], ids=["request", "reply", "client"])
def test_boolean_is_not_a_byte_preserving_integer_substitution(label, part):
    plain, trial = _arms()
    left, right = plain[label][part], trial[label][part]
    left["synthetic"] = {"count": [1]}
    right["synthetic"] = {"count": [True]}
    assert left["synthetic"] == right["synthetic"]
    _reject(plain, trial)


@pytest.mark.parametrize("change", ["wire", "body", "client", "missing", "extra", "substituted", "plain_tag"])
def test_one_sided_changes_and_noncanonical_annotations_are_rejected(change):
    plain, trial = _arms("table")
    request, shown, client = trial["exact"]
    if change == "wire":
        request["function"]["arguments"] += " "
    elif change == "body":
        shown["content"] += SECRET
    elif change == "client":
        client["result"]["data"] += SECRET
    elif change == "missing":
        trial["before"] = deepcopy(plain["before"])
    elif change == "extra":
        real_note = feedback.hint(*plain["before"][:2], mode=feedback.ARGUMENT_MODE)
        shown.update(_tag(shown, real_note))
    elif change == "substituted":
        trial["before"][1].update(_tag(plain["before"][1], SECRET))
    else:
        plain["before"] = deepcopy(trial["before"])
    _reject(plain, trial)


def test_even_an_individually_valid_second_annotation_is_not_in_the_schedule():
    plain, trial = _arms(second_hint=True)
    request, reply, client = plain["repeat"]
    assert query_arguments.confirmed(request, reply, client)
    note = feedback.hint(request, reply, mode=feedback.ARGUMENT_MODE)
    trial["repeat"][1].update(_tag(reply, note))
    assert feedback.visible(request, trial["repeat"][1], mode=feedback.ARGUMENT_MODE) == (reply, True)
    _reject(plain, trial)


@pytest.mark.parametrize(
    "patch", [{"data": SECRET}, {"status": "error"}, {"params": {"kind": "pods"}}, {"name": "other"}]
)
def test_an_identical_but_unverifiable_first_client_cannot_support_a_hint(patch):
    plain, trial = _arms()
    for arm in plain, trial:
        arm["before"][2]["result"].update(patch)
    assert not query_arguments.confirmed(*plain["before"])
    _reject(plain, trial)


@pytest.mark.parametrize("enabled", [False, True])
def test_cli_selects_the_requested_function_once_and_only_prints_the_summary(
    tmp_path, monkeypatch, capsys, enabled
):
    source, jq, out = (tmp_path / name for name in ("source", "jq", "result.json"))
    args = ["--source", str(source), "--jq", str(jq), "--out", str(out)]
    if enabled:
        args.append("--coach-feedback-v2")
    report = {"summary": {"cases": 4}, "synthetic": True, "model_calls": 0}
    run = Mock(return_value=report)
    other = Mock(side_effect=AssertionError("wrong dispatch mode"))
    monkeypatch.setattr(controls, "compare", run if enabled else other)
    monkeypatch.setattr(controls, "reproduce", other if enabled else run)
    assert controls.main(args) == 0
    saved = out.read_bytes()
    assert json.loads(saved) == report and json.loads(capsys.readouterr().out) == report["summary"]
    with pytest.raises(SystemExit) as exc:
        controls.main(args)
    assert exc.value.code == 2 and out.read_bytes() == saved
    run.assert_called_once_with(source, jq)
    other.assert_not_called()


@pytest.mark.parametrize("damage", ["invalid", "nonfinite", "history"])
def test_cli_rejects_untrusted_content_without_disclosing_a_reply_or_writing_a_file(
    tmp_path, monkeypatch, capsys, damage
):
    source, jq, out = (tmp_path / name for name in ("source", "jq", "result.json"))
    args = ["--coach-feedback-v2", "--source", str(source), "--jq", str(jq), "--out", str(out)]
    if damage == "history":
        args.extend(["--history", "not-read"])
    compare = Mock(side_effect=ValueError(SECRET))
    if damage == "nonfinite":
        compare = Mock(return_value={"summary": {"secret": SECRET, "bad": float("nan")}})
    monkeypatch.setattr(controls, "compare", compare)
    monkeypatch.setattr(controls, "reproduce", Mock(side_effect=AssertionError("wrong arm")))
    with pytest.raises(SystemExit) as exc:
        controls.main(args)
    captured = capsys.readouterr()
    assert exc.value.code == 2 and not out.exists() and not captured.out and SECRET not in captured.err
    if damage == "history":
        compare.assert_not_called()
    else:
        compare.assert_called_once_with(source, jq)
