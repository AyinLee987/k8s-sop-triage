"""Only public user numbers enter synthetic monitor replays."""

import json

import pytest

from scripts import monitor_counterfactual as experiment
from triage.remediate import describe
from triage.symptom_scope import MARKER


def prompt(k=4, **overrides):
    data = {
        "seconds": 185,
        "requests": 10,
        "slow_180ms": 4,
        "share_slow": 0.4,
        "p50_ms": 9,
        "p90_ms": 260,
        "p99_ms": 260,
        "http_500": 2,
        "checkout_attempts": k,
        "checkout_failed": 1,
        "checkout_p50_ms": 220,
        "card_rejected": 1,
        **overrides,
    }
    return {"messages": [{"role": "user", "content": MARKER + describe(data, True)}]}


def test_hold_every_global_duration_fixed_and_verify_both_median_rules():
    row = experiment.compare(prompt())
    assert row["can_flip_only_checkout"] and row["can_flip_all_checkout_slow"]
    assert not row["both_current"] and row["range_changed"]
    assert [row[key]["slow_orders"] for key in experiment.SIDES] == [2, 4]
    assert [row["current"][key]["slow_orders"] for key in experiment.SIDES] == [3, 4]
    assert row["minimum"]["current_p50_ms"] == 114.5
    assert row["maximum"]["current_p50_ms"] == 220
    assert experiment._distribution(row["minimum"]) == experiment._distribution(row["maximum"])
    for model in [row, row["current"]]:
        for key in experiment.SIDES:
            groups = model[key]["buckets"]
            assert sum(g["http_500"] for g in groups) == 2
            assert sum(g["http_500"] for g in groups if g["checkout"]) == 1
            assert sum(g["card_refusals"] for g in groups if g["checkout"]) == 1
            assert all(0 <= g["card_refusals"] <= g["http_500"] <= g["count"] for g in groups)
            if model is not row:
                assert model[key]["same_current_summary"]


def test_odd_checkout_count_and_complete_absence_of_slow_requests():
    odd = experiment.compare(prompt(3))
    assert odd["both_current"] and not odd["range_changed"] and not odd["can_flip_only_checkout"]
    assert odd["can_flip_all_checkout_slow"]
    zero = experiment.compare(prompt(3, slow_180ms=0, share_slow=0, p90_ms=12, p99_ms=12, checkout_p50_ms=11))
    assert not any(zero[k] for k in ("ambiguous", "can_flip_only_checkout", "can_flip_all_checkout_slow"))


def test_never_infer_from_hidden_state_or_fabricate_the_original_percentage():
    raw = prompt()
    expected = experiment.compare(raw)
    raw["messages"].append({"role": "assistant", "content": "conflicting"})
    raw["messages"].append({"role": "user", "content": "conflicting"})
    assert experiment.compare({**raw, "before": {"requests": 1}, "observed": []}) == expected
    # Percentage is plausible within the tolerant parser but not byte-identical.
    with pytest.raises(ValueError, match="reproduce"):
        experiment.compare(prompt(share_slow=0.401))
    with pytest.raises(ValueError):
        experiment.compare({"messages": prompt()["messages"] * 2})
    with pytest.raises(ValueError):
        experiment.compare(prompt(checkout_p50_ms=220.5))


def test_never_expand_unbounded_user_counts(monkeypatch):
    monkeypatch.setattr(experiment, "MAX_REQUESTS", 9)
    monkeypatch.setattr(experiment, "_events", lambda *_: pytest.fail("expanded a large sample"))
    with pytest.raises(ValueError):
        experiment.compare(prompt())


def test_only_selected_learning_record_is_read_and_output_is_aggregate(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(experiment, "DEFAULT", tmp_path)
    path = tmp_path / experiment.FILES[0]
    raw = prompt()
    raw["messages"][0]["content"] += "\nDO_NOT_EMIT"
    path.write_text(json.dumps({**raw, "before": "DO_NOT_EMIT"}), encoding="utf8")
    (tmp_path / "other.json").write_text("malformed", encoding="utf8")
    out = tmp_path / "output"
    args = ["--out", str(out), "--run", path.stem]
    assert experiment.main(args) == 0
    assert json.loads(capsys.readouterr().out)["range_changed"] == 1
    text = (out / "report.md").read_text(encoding="utf8")
    data = (out / "witnesses.json").read_text(encoding="utf8")
    assert "| 2 至 4 | 3 至 4 |" in text
    assert set(json.loads(data)["records"]) == {path.stem}
    for token in ("DO_NOT_EMIT", "synthetic-", "http.req.id", MARKER, "cannot process"):
        assert token not in text + data
    for invalid in [args, args[:-1] + ["other"], args[:1] + [str(tmp_path / "no")]]:
        with pytest.raises(SystemExit) as exc:
            experiment.main(invalid)
        assert exc.value.code == 2
    assert not (tmp_path / "no").exists()
    assert (out / "witnesses.json").read_text(encoding="utf8") == data
