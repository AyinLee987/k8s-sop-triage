"""Single counterfactual changes to synthetic visible messages, never a live experiment."""

import json
from copy import deepcopy

import pytest
from test_cart_burst import _group
from test_cart_reply_guards import _page
from test_decision_qualification import _pending
from test_decision_scope import _card, _scenario

from scripts import decision_qualification_trial as lab


def _case(card, parallel, reverse, crlf):
    src = _page("private-log", *(_card() if card else _group(3, 4, 4, 5)), omitted=4)
    user, first, a, second, b = _scenario(card, src, _page("other"))[0]
    if crlf:
        a["content"] = a["content"].replace("\n", "\r\n")
    if parallel:
        first["tool_calls"].extend(second["tool_calls"])
        history = [user, first, *([b, a] if reverse else [a, b])]
    else:
        history = [user, first, a, second, b]
    prompt = user["content"]
    pending = _pending(_scenario(card)[1], True)
    baseline = lab.decision_qualification.preview(history, pending, prompt=prompt)
    assert baseline and baseline.summary["returned"] == 1 + int(parallel and reverse)
    return history, pending, prompt, baseline


@pytest.mark.parametrize("card", [True, False])
@pytest.mark.parametrize("crlf", [True, False])
@pytest.mark.parametrize("parallel,reverse", [(True, True), (True, False), (False, False)])
def test_lines_stay_in_the_same_envelope_and_controls_remain_available(card, crlf, parallel, reverse):
    args = _case(card, parallel, reverse, crlf)
    original = deepcopy(args)
    totals = lab._measure(*args)
    assert args == original
    assert dict(totals) == {
        "answers": 1,
        "source_reply_held": 1,
        "other_reply_unchanged": 1,
        "cited_line_held": 2 if card else 4,
        "other_line_unchanged": 1 if card else 5,
    }


@pytest.mark.parametrize("mode", ["empty", "repeated", "masked", "no_identity"])
def test_never_modify_a_guessed_block(mode):
    history, *_ = _case(True, False, False, False)
    request = history[1]["tool_calls"][0]
    reply = history[2]
    if mode == "empty":
        reply["content"] = ""
    if mode == "repeated":
        reply["content"] += reply["content"]
    if mode == "masked":
        reply["content"] = reply["content"].replace("private-log", lab._MASK)
    if mode == "no_identity":
        reply["tool_call_id"] = "different"
    with pytest.raises((ValueError, TypeError)):
        list(lab._lines(request, reply))


@pytest.mark.parametrize("damage", ["changed", "missing", "other_report", "other_coordinate", "ok"])
def test_distinguish_abstention_from_different_previews(damage):
    history, pending, prompt, baseline = _case(True, False, False, False)
    if damage == "changed":
        prompt += "different"
    if damage == "missing":
        history[2]["content"] = lab._MASK
    if damage == "other_report":
        baseline.report["root_causes"][1]["explains"] = "other"
    if damage == "other_coordinate":
        baseline.summary["issued"] = 5
    result = lab._compare(history, pending, prompt, baseline)
    expected = "held" if damage in ("changed", "missing") else "unchanged" if damage == "ok" else "different"
    assert result == expected


@pytest.mark.parametrize("failed", [True, False])
def test_cli_only_aggregate_counts(monkeypatch, capsys, failed):
    def collect():
        if failed:
            raise ValueError("private path")
        return {"screened": 2, "by_kind": {}}

    monkeypatch.setattr(lab, "collect", collect)
    if failed:
        with pytest.raises(SystemExit) as stop:
            lab.main([])
        assert stop.value.code == 2
        output = capsys.readouterr()
        assert not output.out and "private" not in output.err
    else:
        lab.main([])
        assert json.loads(capsys.readouterr().out) == collect()
