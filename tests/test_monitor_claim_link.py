"""Keep full-prefix scope, stated sample, and actual evidence loss distinct."""

import json

import monitor_checkout_binding as binding
import monitor_claim_blind as private
import pytest

from scripts import monitor_claim_link as score


def test_quote_must_appear_on_its_own_line_without_added_number():
    text = private.redact("foo\nbar baz")
    row = {"grade": "D", "refs": [{"line": 2, "quote": "bar"}], "reason": "claim"}
    assert private.validate(text, row) == ["D", [2]]
    for line, quote in [(2, "foo"), (True, "foo"), (2, "002"), (2, ""), (3, "baz")]:
        row["refs"] = [{"line": line, "quote": quote}]
        with pytest.raises(ValueError):
            private.validate(text, row)
    row["refs"] = []
    for grade in "DBP":
        row["grade"] = grade
        with pytest.raises(ValueError):
            private.validate(text, row)


def test_mask_keeps_measurements_and_distinguishes_identifiers():
    text = private.redact("FL12-r3 P90 548ms\n10.1.2.3 vs 10.1.2.4 10.1.2.3")
    assert text == "001 [ID1] P90 548ms\n002 [ID2] vs [ID3] [ID2]\n"


def test_panel_validates_whole_document_and_ids(tmp_path):
    docs = {"d1": "001 foo\n", "d2": "001 bar\n"}
    panel = tmp_path / "A"
    panel.mkdir()
    rows = []
    tags = private.mapping(docs, "A")
    for tag, name in tags.items():
        (panel / (tag + ".txt")).write_text(docs[name], encoding="utf8")
        rows.append(
            json.dumps({"id": tag, "grade": "O", "refs": [], "reason": "not stated"})
        )
    ratings = panel / "ratings.jsonl"
    ratings.write_text("\n".join(rows), encoding="utf8")
    assert set(private.panel(tmp_path, docs, "A")) == set(docs)
    (panel / "A01.txt").write_text("001 changed\n", encoding="utf8")
    with pytest.raises(ValueError):
        private.panel(tmp_path, docs, "A")
    ratings.write_text("\n".join(rows[:1] * 2), encoding="utf8")
    with pytest.raises(ValueError):
        private.panel(tmp_path, docs, "A")


def test_no_contradiction_from_whole_history_discrepancy():
    grid = {"states": [[4, 0, 0], [27, 5, 3]]}
    bits = score.compare({"gap": grid}, grid)
    assert bits["hidden"] and bits["raw_conflict"]
    result = score.classify(bits, "DD", {"selected": 2, "minimum": 0})
    assert result["direct_gap"] and result["tested"]
    assert not result["numeric_conflict"] and not result["needs_check"]
    assert score.classify(bits, "DD", None)["needs_check"]
    assert not score.classify(bits, "DP", None)["needs_check"]
    assert score.classify(bits, "DP", None)["discordant"]
    assert score.classify(bits, "DB", None)["any_explicit_gap"]
    with pytest.raises(ValueError):
        score.classify(bits, "OP", {"selected": 2, "minimum": 1})


def test_alert_reappearance_and_numeric_recovery_are_distinct():
    first = {"gap": {"states": [[4, 0, 0], [27, 3, 2]]}}
    less = score.compare(first, {"states": [[40, 0, 1], [56, 6, 2]]})
    assert less["understated"] and not less["hidden"] and less["early_silent"]
    assert not less["recovered"]
    full = score.compare(first, {"states": [[40, 6, 2], [56, 6, 2]]})
    assert full["recovered"] and full["raw_conflict"] and not full["gap"]
    with pytest.raises(ValueError):
        score.compare(first, {"states": [[40, 0, 2], [56, 1, 0]]})


def test_application_window_inclusive_at_both_edges_and_unsorted():
    ns = binding.NS
    assert binding.most_in_window([165 * ns, 0, 0, 166 * ns], 165) == 3
    assert binding.most_in_window([0, 165 * ns + 1], 165) == 1
    assert binding.most_in_window([3, 3, 3], 1) == 3
    with pytest.raises(ValueError):
        binding.most_in_window([], 1)


def test_public_audit_counts_only_the_referenced_rows():
    data = score.h.get(score.DOC)
    assert score.h.digest(data) == score.DIGEST
    result = score.summarize(data)
    official, pilot = (result[k]["summary"] for k in ("formal", "pilot"))
    assert (official["tested"], pilot["tested"]) == (4, 1)
    assert (official["direct_gap"], pilot["direct_gap"]) == (1, 1)
    assert (official["early_silent"], pilot["early_silent"]) == (9, 2)
    assert (official["hidden"], pilot["hidden"]) == (3, 0)
    assert (official["lost_claim_conflict"], pilot["lost_claim_conflict"]) == (0, 1)
    assert not (official["needs_check"] or pilot["needs_check"])
    focus = result["pilot"]["cases"][binding.NAME]
    assert focus["lost_claim_conflict"] and not focus["hidden"]
    row = data["subset"][binding.NAME]
    assert row["claim"] == {"selected": 11, "minimum": 2}
    assert (row["span_ns"], row["max_in_165"]) == (213309984547, 8)
    assert [turn for turn, _ in row["timeline"]] == [2, 12, 14]
    for _, point in row["timeline"][1:]:
        assert point["single_repairs"] == [21]
        assert point["preview"][3:] == [0, 0]
    assert row["timeline"][-1][1]["raw"] == [11, 8, 6, 1, 2]


def test_nonoverlapping_reader_citations_cannot_be_counted():
    data = score.h.get(score.DOC)
    data["pilot"][binding.NAME]["A"][1] = [23]
    with pytest.raises(ValueError):
        score.summarize(data)
