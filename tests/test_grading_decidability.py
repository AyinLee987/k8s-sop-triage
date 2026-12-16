"""Synthetic packets only. The same formula must work under reordered causes and repeats."""

import json
from copy import deepcopy

import pytest
import test_make_grading_packet
from test_compare_grades import index, packet, reject
from test_compare_grades import sample as legacy
from test_make_grading_packet import build, rejected, sample, write

from scripts import compare_grades as cg
from triage import grading

lab = test_make_grading_packet.lab


@pytest.fixture(autouse=True)
def repo(tmp_path, monkeypatch):
    monkeypatch.setattr(cg, "REPO", tmp_path)


def _blind(root, flags=(True, False), count=1):
    sample(root, count=count)
    scenarios = root / "scenarios" / "boutique_v4.yaml"
    data = json.loads(scenarios.read_bytes())
    primary = data[0]["answer"]
    primary["decidable"], primary["also"][0]["decidable"] = flags
    write(scenarios, data)
    return build(root)


def _grade(code, credit):
    return {
        "run": code,
        "json_ok": True,
        "causes": [
            {
                "cause": "Q#2",
                "location": "对",
                "mechanism": "如实未定",
                "fate": "找到" if credit else "机制没定",
            },
            {"cause": "Q#1", "location": "对", "mechanism": "对", "fate": "找到"},
        ],
        "extra": [],
        "extra_count": 0,
        "pass": credit,
        "strict_pass": False,
        "verdict": "通过" if credit else "部分",
    }


def _sealed(root, key, *, pass_second):
    path = root / "blind" / "grade.json"
    data = {
        "packet_id": next(iter(key.values()))["packet_id"],
        "runs": [_grade(code, pass_second) for code in key],
    }
    write(path, data)
    return path


@pytest.mark.parametrize("first", [True, False])
@pytest.mark.parametrize("second", [True, False])
def test_each_cause_has_its_own_reference_even_if_reported_in_reverse_order(lab, first, second, capsys):
    key, body = _blind(lab, (first, second), count=2)
    flags = {"Q#1": first, "Q#2": second}
    assert all(item["cause_decidable"] == flags for item in key.values())
    assert "cause_decidable" not in body
    assert body.count("decidable=true") == sum(flags.values())
    assert body.count("decidable=false") == 2 - sum(flags.values())
    path = _sealed(lab, key, pass_second=not second)
    before = path.read_bytes()
    capsys.readouterr()
    cg.main([str(path)])
    out = capsys.readouterr().out
    expected = int(not second) * 2
    assert f"runs 2  pass {expected}" in out and "strict 0" in out
    assert f"2/2 {expected}/2" in out and "cause_decidable" not in out
    assert f"'{str(second).lower()}':" in out
    assert path.read_bytes() == before
    grades, links = cg.load(path)
    counts = cg.score_bounds(grades, links)
    assert counts["pass_min"] == counts["pass_max"] == expected
    assert (
        counts["mechanism_min_at_correct_locations"]
        == counts["mechanism_max_at_correct_locations"]
        == 2 + expected
    )
    assert counts["reference_flags_present"] is True
    invalid = _sealed(lab, key, pass_second=second)
    reject(capsys, invalid)


@pytest.mark.parametrize("bad", [0, 1, None, "false", "true", [], {}])
def test_truthy_strings_or_numbers_must_not_change_the_standard_answer(lab, bad):
    sample(lab)
    path = lab / "scenarios" / "boutique_v4.yaml"
    data = json.loads(path.read_bytes())
    data[0]["answer"]["also"][0]["decidable"] = bad
    write(path, data)
    rejected(lab)


@pytest.mark.parametrize(
    "damage", ["missing", "extra", "invalid", "repeat", "partial", "total", "wrong_id", "not_map"]
)
def test_no_mixed_or_damaged_private_manifest_even_with_a_fresh_receipt(lab, damage, capsys):
    key, _ = _blind(lab, count=2)
    flags = key["Q-A"]["cause_decidable"]
    if damage == "missing":
        del flags["Q#1"]
    elif damage == "extra":
        flags["Q#3"] = True
    elif damage == "invalid":
        flags["Q#1"] = 1
    elif damage == "repeat":
        flags["Q#1"] = False
    elif damage == "partial":
        del key["Q-A"]["cause_decidable"]
    elif damage == "total":
        key["Q-A"]["cause_decidable"] = {}
    elif damage == "wrong_id":
        flags["Other#2"] = flags.pop("Q#2")
    else:
        key["Q-A"]["cause_decidable"] = [True, False]
    receipt = grading.packet_id(key)
    for link in key.values():
        link["packet_id"] = receipt
    write(lab / "blind" / "blind_key.json", key)
    path = _sealed(lab, key, pass_second=True)
    capsys.readouterr()
    reject(capsys, path)


def test_changed_flags_or_removing_all_flags_invalidates_the_original_receipt(lab, capsys):
    key, _ = _blind(lab)
    path = _sealed(lab, key, pass_second=True)
    capsys.readouterr()
    altered = deepcopy(key)
    altered["Q-A"]["cause_decidable"]["Q#2"] = True
    for remove in (False, True):
        if remove:
            altered["Q-A"].pop("cause_decidable")
        assert grading.packet_id(altered) != key["Q-A"]["packet_id"]
        write(path.with_name("blind_key.json"), altered)
        reject(capsys, path)


def test_grade_supplied_flags_cannot_relax_the_local_reference(lab, capsys):
    key, _ = _blind(lab, (True, True))
    path = _sealed(lab, key, pass_second=True)
    data = json.loads(path.read_bytes())
    data["runs"][0]["causes"][0]["decidable"] = False
    data["runs"][0]["cause_decidable"] = {"Q#2": False}
    write(path, data)
    capsys.readouterr()
    reject(capsys, path)


@pytest.mark.parametrize("manifest", [False, True])
@pytest.mark.parametrize("claimed", [False, True])
def test_legacy_missing_requirement_does_not_invent_a_definitive_classification(manifest, claimed, capsys):
    key, rows, ledger = legacy(repeats=1, manifest=manifest)
    if not claimed:
        rows[0].update({"pass": False, "verdict": "部分"})
        rows[0]["causes"][1]["fate"] = "机制没定"
    path = packet(key, rows)
    index(ledger)
    original = path.read_bytes()
    cg.main([str(path)])
    out = capsys.readouterr().out
    assert (
        "without cause_decidable" in out and "0..1/1" in out and "Pass range without decidability: 0..1" in out
    )
    assert path.read_bytes() == original and f"runs 1  pass {int(claimed)}" in out


def test_legacy_pass_and_fail_compatible_separately_but_impossible_together(capsys):
    key, rows, _ = legacy()
    rows[0].update({"pass": False, "verdict": "部分"})
    rows[0]["causes"][1]["fate"] = "机制没定"
    reject(capsys, packet(key, rows))


def test_legacy_failure_can_still_depend_on_a_different_cause(capsys):
    key, rows, ledger = legacy()
    rows[0].update({"pass": False, "verdict": "部分"})
    rows[0]["causes"][0].update(mechanism="如实未定", fate="机制没定")
    index(ledger)
    cg.main([str(packet(key, rows))])
    assert "Pass range without decidability: 0..2" in capsys.readouterr().out


def test_a_missing_requirement_cannot_rescue_a_run_with_extras():
    key, rows, _ = legacy(repeats=1)
    row = rows[0]
    row.update(
        {"pass": False, "verdict": "部分", "extra": [{"object": "demo", "kind": "后台服务"}], "extra_count": 1}
    )
    result = cg.score_bounds(*cg.load(packet(key, rows)))
    assert result["pass_min"] == result["pass_max"] == 0
    assert result["runs_with_honest_uncertainty"] == result["among_them_with_extras"] == 1
    assert result["mechanism_min_at_correct_locations"] == 1
    assert result["mechanism_max_at_correct_locations"] == 2


@pytest.mark.parametrize("some_correct", [False, True])
def test_wrong_vs_partial_requires_looking_at_every_location(some_correct, capsys):
    key, rows, ledger = legacy(repeats=1)
    rows[0]["causes"][0].update(location="错", mechanism="-", fate="漏掉")
    rows[0]["causes"][1].update(
        location="对" if some_correct else "没定",
        mechanism="错",
        fate="机制没定" if some_correct else "位置没定",
    )
    rows[0].update({"pass": False, "verdict": "部分" if some_correct else "错"})
    index(ledger)
    cg.main([str(packet(key, rows))])
    assert "pass 0" in capsys.readouterr().out
    rows[0]["verdict"] = "错" if some_correct else "部分"
    reject(capsys, packet(key, rows, "bad"))


def test_bounds_only_uses_one_checked_index_and_outputs_only_counts(capsys):
    key, rows, ledger = legacy(manifest=False)
    src = packet(key, rows)
    other = packet(key, rows, "other")
    path = index(ledger)
    cg.main(["--bounds-only", str(src)])
    out = capsys.readouterr().out
    assert not any(k in out for k in ["XX45", "pilot-1", "never echo", "tokens", "jsonl", "file"])
    result = json.loads(out)
    assert result["pass_min"] == 0 and result["pass_max"] == 2
    assert not any(
        result[k]
        for k in ("reference_flags_present", "cause_manifest_present", "receipt_present", "plan_known")
    )
    assert all(type(n) in (int, bool) for n in result.values())
    reject(capsys, "--bounds-only", src, other)
    path.write_text(json.dumps(ledger[0]) + "\n", encoding="utf8")
    reject(capsys, "--bounds-only", src)
