"""A correct point attached to an unrelated line is not a localization success."""

from scripts import monitor_localize_score as s


def grade(*rows, version="original"):
    marks = [
        [line, valid, refs, str(i)] for i, (line, valid, refs, _) in enumerate(rows)
    ]
    return s.grade(
        [s.t.FOCUS, version, "C", 1],
        marks,
        {str(i): row[-1] for i, row in enumerate(rows)},
    )


def test_proof_source_and_position_are_separate():
    evidence = ["slow", "span", "sources", "local"]
    weak = grade((20, True, [21, 26], evidence), (27, True, [26], ["scope"]))
    assert weak["evidence_anywhere"] and weak["cross"] and not weak["proved"]
    valid = grade((20, True, [], ["other"]), (23, True, [21, 26], evidence))
    assert valid["proved"] == valid["pages"] == valid["limited_fix"] == 1
    assert not valid["first_proof"]
    early = grade((23, True, [21], evidence))
    assert early["first_proof"] == 1 and not early["pages"]
    assert not grade((23, False, [21, 26], evidence))["proved"]


def test_edited_report_retains_evidence_but_not_original_claim():
    assert not grade((23, True, [21, 26], ["slow"]), version="both")["proved"]
    assert grade((27, True, [26], ["scope"]), version="table")["cross"]
    assert s.grade([s.t.FOCUS, "original", "B", 1], None, {}) == {
        "assigned": 1,
        "valid": 0,
    }


def test_all_assigned_controls_remain_in_totals():
    data = s.h.get(s.DOC)
    assert s.h.digest(data) == s.DIGEST
    groups = s.summarize(data)["groups"]
    for key, cases in groups.items():
        total = 12 if key == "control" else 6
        assert sum(x["assigned"] for x in cases.values()) == total
        assert sum(x["cited"] for x in cases.values()) == total * 3
    for marker, n in (
        ("proved", 5),
        ("line_23", 4),
        ("first_proof", 1),
        ("pages", 2),
        ("evidence_anywhere", 6),
    ):
        assert sum(x[marker] for x in groups["original"].values()) == n
    assert sum(x["cross"] for x in groups["table"].values()) == 5
    assert not sum(x["located"] for x in groups["both"].values())
    assert not sum(x["false_alarm"] for x in groups["control"].values())
    for v in ("original", "table", "both"):
        assert data["baseline"][s.t.FOCUS + "/" + v][0]["flag"]
