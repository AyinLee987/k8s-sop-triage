import json

import pytest

from scripts.evidence_scope_score import evaluate


def pick(name, digest="x", *, named=True, side=False, cross=False):
    return {
        "name": name,
        "digest": digest,
        "named": named,
        "sidecar": side,
        "cross": cross,
    }


def row(case, *picks, material="m"):
    return {"case": case, "run": "A1", "material": material, "picks": list(picks)}


TRUTH = {c: {"ok": "cpu"} for c in ("FL01", "FL02", "FL09")}


def test_gate_and_overlapping_flags():
    a = row("FL01", pick("bad", named=False, side=True), pick("ok", cross=True))
    b = row("FL02", pick("bad", side=True), pick("ok"))
    result = evaluate([a, a, b], TRUTH)
    json.dumps(result)
    assert result["advance"]
    assert result["all"] == result["primary"]
    unique, counts = result["primary"]["unique"], result["primary"]["occurrences"]
    assert unique["all"]["n"] == 4
    assert unique["V"] == {
        "n": 2,
        "wrong": 2,
        "right": 0,
        "rows": 3,
        "wrong_cases": ["FL01", "FL02"],
    }
    assert unique["added"]["n"] == unique["U"]["n"] == 1
    assert unique["cross"]["right"] == 1
    assert unique["none"]["n"] == 0
    assert unique["random"] == 1
    assert counts["V"]["wrong"] == 3
    assert counts["random"] == counts["matched"] == 1.5
    assert counts["u_first"] == 2.5


def test_example_cannot_supply_missing_second_case():
    data = [row(c, pick("bad", side=True), pick("ok")) for c in ("FL01", "FL09")]
    result = evaluate(data, TRUTH)
    assert all(result["all"]["checks"].values())
    assert result["example"]["rows"] == 1
    assert not result["primary"]["checks"]["two_cases"]
    assert not result["advance"]


def test_matched_by_material_and_case_with_repeated_choices():
    # Two fixed U draws and one sidecar among two remaining draws in FL01/m.
    u = row("FL01", pick("bad", named=False))
    data = [
        u,
        u,
        row("FL01", pick("other", side=True), pick("ok")),
        row("FL01", pick("ok"), material="later"),
        row("FL02", pick("ok")),
    ]
    scored = evaluate(data, TRUTH)["all"]
    assert scored["unique"]["all"]["n"] == 4
    counts = scored["occurrences"]
    assert counts["random"] == 1.5
    assert counts["matched"] == 2.25
    assert counts["u_first"] == 2.5


def test_distinct_digests_and_no_new_burden():
    data = [
        row("FL01", pick("bad", side=True), pick("ok", side=True)),
        row("FL01", pick("ok", "other")),
        row("FL02", pick("bad", side=True), pick("ok")),
    ]
    result = evaluate(data, TRUTH)
    assert result["all"]["unique"]["all"]["n"] == 5
    assert result["all"]["unique"]["V"]["rows"] == 2
    assert not result["all"]["checks"]["no_new_right"]
    assert not result["advance"]


def test_none_and_empty_have_no_citations():
    rows = [
        row("FL01"),
        {**row("FL01"), "picks": None},
        row("FL01", pick("bad", named=False)),
    ]
    data = evaluate(rows, {"FL01": {"ok": "cpu", "two": "network"}})
    scored = data["primary"]
    assert scored["invalid"] == scored["empty"] == 1
    assert scored["missed"] == scored["targets"] == 4
    assert scored["missing_rows"] == 2
    assert scored["unique"]["all"]["n"] == 1
    assert scored["occurrences"]["matched"] == scored["occurrences"]["u_first"] == 1
    assert not scored["checks"]["beats_u_first"]
    assert data["example"]["occurrences"]["random"] == 0
    assert not data["advance"]


def test_tie_with_u_first_disqualifies():
    rows = [row(c, pick("bad", named=False), pick("ok")) for c in ("FL01", "FL02")]
    rows.append(row("FL02", pick("other", side=True), material="alone"))
    result = evaluate(rows, TRUTH)
    assert result["all"]["checks"]["beats_matched"]
    assert not result["all"]["checks"]["beats_u_first"]
    assert not result["advance"]


def test_same_citation_cannot_change_visibility():
    rows = [row("FL01", pick("bad", named=False)), row("FL01", pick("bad"))]
    with pytest.raises(ValueError, match="inconsistent visibility"):
        evaluate(rows, TRUTH)
