"""Loss from separating a real shared wait, independently of counting incident failures."""

import json
from copy import deepcopy

import pytest
from test_business_refusal import trials

from experiments.business import refusal_scope as lab


def test_same_four_http_outcomes_differ_only_after_reading_the_right_controls():
    data = trials()
    before = deepcopy(data)
    result = lab.compare(data)
    assert data == before and result["tasks"] == 3 and result["scope_disagreements"] == 0
    assert result["orders"] == 44 and result["model_calls"] == 0
    policies = result["policies"]
    assert list(policies) == ["hold_all", "display_rule", "single_change", "identify_mechanism", "slot_first"]
    assert [s["separate_independent"] for s in policies.values()] == [0, 1, 1, 1, 1]
    assert [s["separate_shared"] for s in policies.values()] == [0, 2, 1, 0, 0]
    assert [s["page_reads"] for s in policies.values()] == [0, 0, 3, 8, 5]
    assert [s["slot_reads"] for s in policies.values()] == [0, 0, 0, 2, 3]
    for counts in policies.values():
        assert counts["comparison_reads"] + counts["slot_reads"] == counts["page_reads"]
        assert counts["separate_independent"] + counts["hold_independent"] == 1
        assert counts["separate_shared"] + counts["hold_shared"] == 2


def test_hidden_intervention_labels_can_only_change_scoring(monkeypatch):
    data = trials()
    before = lab.compare(data)
    monkeypatch.setattr(lab.lab, "EXPECTED", dict.fromkeys(lab.lab.EXPECTED, "other_only"))
    after = lab.compare(data)
    assert before["scope_disagreements"] == after["scope_disagreements"] == 0
    for name, original in before["policies"].items():
        revised = after["policies"][name]
        assert revised["page_reads"] == original["page_reads"]
        assert revised["separate_independent"] == original["separate_independent"] + original["separate_shared"]
        assert revised["hold_shared"] == revised["separate_shared"] == 0


def test_incomplete_evidence_only_costs_an_attempt_and_cannot_trigger_removal(monkeypatch):
    reader = lab.lab._reader

    def missing(rows, controls):
        read = reader(rows, controls)
        return lambda key: None if key == "slot" else read(key)

    monkeypatch.setattr(lab.lab, "_reader", missing)
    result = lab.compare(trials())
    assert result["policies"]["identify_mechanism"]["page_reads"] == 8
    checked = result["policies"]["slot_first"]
    assert checked["page_reads"] == checked["slot_reads"] == 3
    assert checked["separate_independent"] == checked["separate_shared"] == 0


def test_cli_validates_all_interventions_and_never_publishes_individual_samples(tmp_path, capsys):
    data = trials()
    source = tmp_path / "lab.json"
    dest = tmp_path / "comparison.json"
    args = [str(source), "--out", str(dest)]
    source.write_text(json.dumps(data), encoding="utf8")
    assert lab.main(args) == 0
    output = dest.read_bytes()
    assert json.loads(output) == lab.compare(data)
    assert json.loads(source.read_bytes()) == data
    for key in (b"G011", b"slot_us", b"rejected_ms", b"trials", b"http_ms"):
        assert key not in output
    with pytest.raises(SystemExit):
        lab.main(args)
    assert dest.read_bytes() == output
    malformed = tmp_path / "bad.json"
    data["trials"][0]["G000"][0]["private-marker"] = "private-data"
    source.write_text(json.dumps(data), encoding="utf8")
    with pytest.raises(SystemExit):
        lab.main([str(source), "--out", str(malformed)])
    assert not malformed.exists()
    captured = capsys.readouterr()
    assert "private-" not in captured.out + captured.err
