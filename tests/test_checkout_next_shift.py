"""No model calls. Verify the experiment only changes the designated note and instruction."""

from collections import Counter

import pytest

from scripts import checkout_next_shift as shift


def test_paired_inputs_keep_report_and_first_review():
    reports = {k: (f"原稿{k}\n重复段\n重复段", f"第一项{k}") for k in shift.HASHES}
    jobs = shift.jobs(reports)
    assert len(jobs) == 24
    assert Counter(j[0][:2] for j in jobs.values()) == {
        (k, arm): 2 for k in reports for arm in "ABCD"
    }
    indexed = {key: (body, ask) for key, body, ask, _ in jobs.values()}
    for k, (original, note) in reports.items():
        for i in (1, 2):
            (a, aa), (b, bb), (c, cc), (d, dd) = [indexed[k, arm, i] for arm in "ABCD"]
            assert a == d == original
            assert b == c == original + "\n\n原作者复核附注\n" + note
            assert aa == bb and cc == dd and dd.replace(shift.HINT, "") == aa
            assert shift.HINT in dd and shift.HINT not in aa


def test_actions_are_separate_from_interpretation_and_assignment():
    answers = {
        s: {
            "valid": True,
            "answer": {
                "first": f"action {s}",
                "basis": "hidden",
                "missing": "missing",
                "interpret": "hidden",
            },
            "usage": {"tokens": 10},
        }
        for s in shift.design()
    }
    answers["07"]["valid"] = False
    first = shift.view(answers, actions_only=True)
    full = shift.view(answers, actions_only=False)
    assert set(first) == set(full)
    assert len(first) == 23
    assert sorted(shift.aliases().values()) == sorted(shift.design())
    assert set(first.values()) == {f"action {s}" for s in answers if s != "07"}
    assert all(first[k] == v["first"] for k, v in full.items())


@pytest.mark.parametrize(
    "bad",
    [
        "sop-copy-fake",
        "10.0.0.9",
        "sop-lab",
        "sk-" + "x" * 36,
        "https://example.invalid",
        "FL04-r2",
    ],
)
def test_reader_aliases_reject_private_or_labelled_input(bad):
    with pytest.raises(ValueError):
        shift.safe("unsafe " + bad)


def test_published_first_action_and_full_answer_are_sealed_separately():
    data = shift.h.get(shift.FILE)
    report = shift.summarize(data)
    assert report["actual"]["sessions"] == 24
    for arm in report["arms"].values():
        assert arm["P"] == arm["K"] == arm["S"] == arm["valid"] == 6
        assert all(arm[k] == 0 for k in "ENLX")
        assert all(arm["P_" + k] == 2 for k in "JRY")
    data["records"]["01"]["answer"]["missing"] += "额外内容"
    with pytest.raises(ValueError):
        shift.summarize(data)
