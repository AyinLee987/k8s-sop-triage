import io

import pytest

from scripts import p0_rpc_cards
from scripts import p0_rpc_eval as evaluation
from scripts import p0_rpc_trial as trial


def test_evaluator_with_synthetic_policy_on_archive(tmp_path, monkeypatch):
    def fake(folder, prompt, shape, *, fixed_read):
        if shape == trial.LABEL:
            return {"result": {"location": "unknown", "reason": "synthetic"}}
        options = shape["properties"]["action"]["enum"]
        action = "stop" if len(options) == 4 else options[0]
        return {
            "result": {
                "keep": "Q",
                "lead": "Q",
                "action": action,
                "reason": "synthetic",
            }
        }

    monkeypatch.setattr(trial, "call", fake)
    monkeypatch.setattr(trial, "verify_session", fake)
    before = trial.execute(tmp_path, audit=False)
    real = p0_rpc_cards.truth

    def checked():
        assert (tmp_path / "reachability.json").is_file()
        return real()

    monkeypatch.setattr(p0_rpc_cards, "truth", checked)
    rows = evaluation.score(tmp_path, audit=False)
    assert evaluation.score(tmp_path) == rows
    assert len(rows) == 144 and len([r for r in rows if r["free"]]) == 36
    assert all(r["first"] == "stop" and r["used"] == 0 for r in rows if r["free"])
    assert all(r["direct_first"] and r["ticks_first"] for r in rows)
    assert sum(r["prior"] for r in rows) == 32
    out = io.StringIO()
    evaluation.publish(rows, out)
    assert len(out.getvalue().splitlines()) == 145
    assert "send" not in out.getvalue() and "elapsed" not in out.getvalue()
    data, initial, paths, labels = before
    with pytest.raises(ValueError):
        evaluation.locations(data, initial, paths[:-1], labels[:-1])
    with pytest.raises(ValueError):
        evaluation.locations(data, initial, paths + paths, labels + labels)
    row = next(x for _, x in paths if x["history"])
    row["history"][0]["value"] = "modified"
    with pytest.raises(ValueError):
        evaluation.locations(data, initial, paths, labels)
