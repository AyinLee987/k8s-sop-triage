"""Synthetic negative controls for FL cost inputs. No archived source or installed Holmes."""

import json
from copy import deepcopy

import pytest
from test_feedback_cost import _record, _write
from test_log_arguments import broken
from test_trajectory_cost import SECRET

from scripts import trajectory_cost as cost
from triage import cart_feedback, endpoint_feedback, log_arguments, tool_evidence

_MODES = {
    "cart": ("cart_feedback_mode", cart_feedback.MODE),
    "endpoint": ("endpoint_feedback_mode", endpoint_feedback.MODE),
    "log": ("log_feedback_mode", log_arguments.HINT_MODE),
}


def _reject(source, tmp_path, capsys, mode=None):
    out = tmp_path / "rejected"
    with pytest.raises(ValueError):
        cost.analyze(source, feedback=mode)
    flags = [] if mode is None else ["--feedback", mode]
    with pytest.raises(SystemExit) as exc:
        cost.main([str(source), "--out", str(out), *flags])
    captured = capsys.readouterr()
    assert exc.value.code == 2 and not out.exists() and not captured.out
    for secret in (
        SECRET,
        "fixture-private",
        "synthetic-0",
        "health|PiNg",
        "request complete",
        "tool_call_metadata=",
    ):
        assert secret not in captured.err


@pytest.mark.parametrize("mode", _MODES)
@pytest.mark.parametrize("history", ["messages", "conversation_history"])
@pytest.mark.parametrize("strip", [False, True])
def test_baseline_rejects_opt_in_headers_or_log_error_suffix_even_after_mode_removal(
    tmp_path, capsys, mode, history, strip
):
    raw = _record(mode)
    if strip:
        del raw[_MODES[mode][0]]
    raw[history] = raw.pop("messages")
    before = deepcopy(raw)
    source = _write(tmp_path / cost.FILES[0], raw)
    assert cost.sources(source) == [source]
    assert cost.audit(raw)[0]["total_tokens"] == 122 and raw == before
    _reject(source, tmp_path, capsys)


@pytest.mark.parametrize(
    "key,value",
    [
        *_MODES.values(),
        ("cart_feedback_mode", None),
        ("endpoint_feedback_mode", "fixture-private"),
        ("log_feedback_mode", False),
        ("cart_hint_count", 0),
        ("endpoint_hint_count", 0),
        ("cart_hint_count", False),
    ],
)
def test_declarations_alone_are_not_baseline_even_with_zero_exposure(tmp_path, capsys, key, value):
    raw = {**_record(None), key: value}
    _reject(_write(tmp_path / cost.FILES[0], raw), tmp_path, capsys)


@pytest.mark.parametrize("where", ["arguments", "body", "assistant"])
def test_ordinary_words_in_queries_or_prose_do_not_change_baseline_outputs(tmp_path, where):
    path = tmp_path / cost.FILES[0]
    raw = _record(None)
    baseline = cost.analyze(_write(path, raw))
    before = tmp_path / "before"
    assert cost.main([str(path), "--out", str(before)]) == 0
    markers = dict(_MODES.values())
    markers.update({cart_feedback.KEY: "fixture-private", endpoint_feedback.KEY: "fixture-private"})
    words = tool_evidence._META + json.dumps(markers) + log_arguments.hint(log_arguments.diagnose(broken()))
    call = raw["tool_calls"][0]
    reply = raw["messages"][3]
    if where == "arguments":
        params = {**markers, "text": words}
        raw["messages"][2]["tool_calls"][0]["function"]["arguments"] = json.dumps(params)
        call["result"]["params"] = params
        reply["content"] = tool_evidence._ECHO + json.dumps(params) + tool_evidence._END + reply["content"]
    elif where == "body":
        meta = {k: call[k] for k in ("tool_name", "tool_call_id")}
        call["result"]["data"] = words
        reply["content"] = tool_evidence._META + json.dumps(meta) + words
    else:
        raw["messages"][-1]["content"] = words
    assert cost.analyze(_write(path, raw), feedback=None) == baseline
    after = tmp_path / "after"
    assert cost.main([str(path), "--out", str(after)]) == 0
    for name in ("summary.json", "report.md", "calls.csv"):
        assert (before / name).read_bytes() == (after / name).read_bytes()


@pytest.mark.parametrize(
    "selected,last",
    [(None, "cart"), ("cart", None), ("cart", "endpoint"), ("endpoint", "log"), ("log", "cart")],
)
def test_one_incompatible_last_record_invalidates_the_entire_cohort(tmp_path, capsys, selected, last):
    folder = tmp_path / "cohort"
    folder.mkdir()
    ordinary = _record(selected)
    for name in cost.FILES[:-1]:
        _write(folder / name, ordinary)
    _write(folder / cost.FILES[-1], _record(last))
    assert len(cost.sources(folder)) == len(cost.FILES)
    _reject(folder, tmp_path, capsys, selected)


@pytest.mark.parametrize("mode", _MODES)
@pytest.mark.parametrize(
    "damage", ["plain", "foreign", "old_prompt", "missing_mode", "shadow", "compaction", "failure"]
)
def test_explicit_mode_requires_an_intact_matching_v4_record(tmp_path, capsys, mode, damage):
    raw = _record(mode)
    key, _ = _MODES[mode]
    if damage == "plain":
        raw = {**_record(None), "prompt_version": "v4"}
    elif damage == "foreign":
        raw[key] = "fixture-private"
    elif damage == "old_prompt":
        raw["prompt_version"] = "v3"
    elif damage == "missing_mode":
        del raw[key]
    elif damage == "shadow":
        raw["conversation_history"] = deepcopy(raw["messages"])
        raw["conversation_history"][-1]["content"] = "fixture-private"
    elif damage == "compaction":
        raw["num_compactions"] = 1
    else:
        raw["error"] = "fixture-private"
    _reject(_write(tmp_path / cost.FILES[0], raw), tmp_path, capsys, mode)


@pytest.mark.parametrize("mode", _MODES)
def test_experiment_does_not_accept_a_second_mode(tmp_path, capsys, mode):
    raw = _record(mode)
    other, value = _MODES["endpoint" if mode == "cart" else "cart"]
    raw[other] = value
    _reject(_write(tmp_path / cost.FILES[0], raw), tmp_path, capsys, mode)


@pytest.mark.parametrize("mode", ["cart", "endpoint"])
@pytest.mark.parametrize("damage", ["count", "hint", "id", "params"])
def test_exposure_is_not_reconstructed_from_a_corrupt_delivery(tmp_path, capsys, mode, damage):
    raw = _record(mode)
    if damage == "count":
        raw[mode + "_hint_count"] = 1
    elif damage == "hint":
        reply = next(m for m in raw["messages"] if m["role"] == "tool")
        hint = cart_feedback._HINTS["ping"] if mode == "cart" else endpoint_feedback.ADDRESS
        assert hint in reply["content"]
        reply["content"] = reply["content"].replace(hint, "fixture-private")
    elif damage == "id":
        raw["tool_calls"][0]["tool_call_id"] = "fixture-private"
    else:
        raw["tool_calls"][0]["result"]["params"] = {}
    _reject(_write(tmp_path / cost.FILES[0], raw), tmp_path, capsys, mode)


@pytest.mark.parametrize("bad", ["CART", "mixed", "none", ""])
def test_unknown_mode_never_silently_enables_baseline_analysis(tmp_path, capsys, bad):
    _reject(_write(tmp_path / cost.FILES[0], _record(None)), tmp_path, capsys, bad)


@pytest.mark.parametrize("mode", _MODES)
@pytest.mark.parametrize("damage", ["incomplete_usage", "answer_mismatch", "no_answer", "truncated"])
def test_declared_experiment_is_not_a_complete_investigation_when_receipt_is_damaged(
    tmp_path, capsys, mode, damage
):
    raw = _record(mode)
    if damage == "incomplete_usage":
        raw["usage_incomplete"] = True
    elif damage == "answer_mismatch":
        raw["result"] = "fixture-private"
    elif damage == "no_answer":
        del raw["result"]
    else:
        raw["finish_reason"] = "length"
    _reject(_write(tmp_path / cost.FILES[0], raw), tmp_path, capsys, mode)


@pytest.mark.parametrize(
    "original,declared", [("cart", "log"), ("endpoint", "log"), ("log", "cart"), ("log", "endpoint")]
)
def test_relabeling_a_hint_from_another_mode_does_not_prove_assignment(tmp_path, capsys, original, declared):
    raw = _record(original)
    del raw[_MODES[original][0]]
    key, value = _MODES[declared]
    raw[key] = value
    _reject(_write(tmp_path / cost.FILES[0], raw), tmp_path, capsys, declared)


@pytest.mark.parametrize("bad", [True, 0, [], {}])
def test_malformed_mode_is_rejected_before_opening_source(bad):
    with pytest.raises(ValueError, match="feedback group"):
        cost.analyze(None, feedback=bad)


@pytest.mark.parametrize("change", [{"usage_incomplete": 0}, {"usage_incomplete": None}, {"record_only": True}])
def test_experiment_requires_finalized_usage(tmp_path, capsys, change):
    source = _write(tmp_path / cost.FILES[0], {**_record("cart"), **change})
    _reject(source, tmp_path, capsys, "cart")
