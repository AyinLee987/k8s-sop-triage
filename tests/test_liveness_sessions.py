import pytest

from scripts import liveness_sessions as s


def test_gate_ineligible_same_evidence_and_no_expansion_to_double_fault_claim():
    def row(slow, old=(), **extra):
        return {
            "available": True,
            "overlap": False,
            "rules": {"slow": slow, "failed": old},
            **extra,
        }

    gold = {k: {"frontend": "network"} for k in "abcdef"}
    gold["a"]["cartservice"] = "cpu"
    eligible = ["frontend"]
    rows = {
        "a": row(eligible),
        "b": row(eligible, eligible),
        "c": row(eligible, overlap=True),
        "d": row(eligible, available=False),
        "e": row([*eligible, "mail"]),
        "f": row([]),
    }
    assert not s.gate(rows, gold)["proceed"]
    rows["f"] = row(eligible)
    assert s.gate(rows, gold) == {
        "eligible": ["a", "f"],
        "dual": ["a"],
        "proceed": True,
        "single_exploration": True,
    }


def test_cannot_cite_an_absent_panel():
    record = {"usable": [1, 3], "available": True, "rows": 2}
    assert s.usable(record, "B") == s.usable(record, "C") == [1, 3, 101, 102]
    assert s.usable(record, "A") == [1, 3]
    with pytest.raises(ValueError):
        s.p.intake.mark(
            {"suspects": [{"service": "frontend", "ref": 101}]}, s.usable(record, "A")
        )
    record["available"] = False
    assert s.usable(record, "C") == [1, 3]


def test_job_manifest_reverses_each_case():
    manifest = s.verified()
    keys = s.p.verified()
    assert len(keys) == 11 and len(manifest["jobs"]) == 66
    for k in keys:
        codes = [code for name, code in manifest["jobs"].values() if name == k]
        assert {a + b for a in "ABC" for b in "12"} == set(codes)
        assert [x[0] for x in codes[:3]] == [x[0] for x in codes[:2:-1]]
    assert manifest["screen"]["dual"] == ["FL04"]
    assert manifest["screen"]["single_exploration"]


def test_prompts_only_change_supplement_and_never_print_final_text():
    work = {
        "intro": {},
        "logs": [],
        "answer": "not to disclose",
        "panel": {"A": [], "B": [{"号": 101}], "C": [{"号": 101, "慢次数": 3}]},
    }
    a, b, c = [s.prompt(work, arm) for arm in "ABC"]
    assert "not to disclose" not in c
    assert b == c.replace(',"慢次数":3', "")
    assert a == b.replace('{"号":101}', "")
