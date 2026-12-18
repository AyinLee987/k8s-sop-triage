"""Check the local shadow experiment without installing provider dependencies."""

import json
from copy import deepcopy

import pytest
from test_cart_stream import _ARGS
from test_cart_write_timing import _GET, _ORDER, _POST, entry, front
from test_decision_observer import _inspect, _tools
from test_decision_preview_observer import _model

from scripts import cart_write_stream as trial


@pytest.mark.parametrize("enabled", [False, True])
@pytest.mark.parametrize("kind", trial._CASES)
def test_only_actual_stopped_answers_offer_local_review(kind, enabled):
    rows = []
    if kind != "missing":
        rows += entry(pod=trial._CART)
    if kind != "empty":
        extra = [_POST] if kind in ("post", "failed_post") else []
        rows += front(_GET, _ORDER, *extra, pod=trial._FRONT)
    rows.append({"role": "assistant", "content": trial._answer(kind)})
    actor = trial._Capture([], **_ARGS, evidence=enabled)
    saved = deepcopy(rows)
    for i, row in enumerate(rows):
        if row["role"] == "assistant":
            model = _model(row)
            _inspect(actor, model)
            assert actor.choose(rows[:i], model, compacted=False, tools=_tools()) is model
            if model.tool_calls:
                assert not actor.draft and not actor.cart_write_check
    assert bool(actor.draft) == (enabled and kind in ("entry", "redirect"))
    assert bool(actor.cart_write_check) == (enabled and kind in ("entry", "redirect", "scalar", "second"))
    assert actor.tool_checks == len(rows) // 2
    assert rows == saved and not actor.active
    assert all(key not in repr(vars(actor)) for key in ("hidden", trial._GROUP, trial._CART, trial._FRONT))


@pytest.mark.parametrize("existed", [False, True])
def test_exclusive_aggregate_file_and_no_private_error(monkeypatch, tmp_path, capsys, existed):
    output = tmp_path / "counts.json"
    args = ["--source", ".", "--logs-source", ".", "--cache-source", ".", "--out", str(output)]
    calls = []

    def fake(*_args):
        calls.append(1)
        if existed:
            return {"per_arm": {"original": {"loops": 1}}}
        raise ValueError("private-input")

    monkeypatch.setattr(trial, "reproduce", fake)
    if existed:
        trial.main(args)
        assert json.loads(output.read_bytes())["per_arm"]["original"] == {"loops": 1}
    with pytest.raises(SystemExit) as error:
        trial.main(args)
    assert error.value.code == 2 and len(calls) == 1 and output.exists() == existed
    out, err = capsys.readouterr()
    assert "private-input" not in out + err and "Could not confirm" in err
