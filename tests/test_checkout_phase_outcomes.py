"""R172. Verify the screen-only grading and the draft-first seal."""

from copy import deepcopy

import pytest

from scripts import checkout_phase_outcomes as check

task = check.task


@pytest.fixture
def cases():
    return task.examples(task.archives())


def test_visible_from_pages(cases):
    for cell in task.design(cases).values():
        pages = task.pages(cases, cell)
        expected = task.reference(cases, cell)
        assert [check.visible(pages[:i]) for i in (1, 2, 3)] == expected
        with pytest.raises(ValueError):
            check.visible([pages[0], pages[1].replace("路本次", "错误")])
    item = deepcopy(cases["R172", 2, "B"])
    cases["R172", 2, "B"] = item
    cell = ("R172", 2, "B"), "AB", "history"
    item["history"] = {"pre": [5, 5], "post": [1, 1]}
    item["now"] = {"pre": [8, 10], "post": [6, 7]}
    assert check.visible(task.pages(cases, cell)) == "open"
    item["now"]["post"][0] += 1
    assert check.visible(task.pages(cases, cell)) == "post"
    item["now"] = {"pre": [1, 4], "post": [0, 1]}
    assert check.visible(task.pages(cases, cell)) == "open"


def test_seal_before_reports_and_reject_changed_text(cases, tmp_path):
    fake = {
        "notes": [
            "核定=支付前\n首查=待定",
            "核定=待定\n首查=待定",
            "核定=支付后\n首查=支付后",
        ]
    }
    rows = {k: {"response": deepcopy(fake)} for k in task.design(cases)}
    rows["03"]["response"] = None
    where = tmp_path / "blind"
    with pytest.raises(FileNotFoundError):
        check.drafts(cases, rows, where)
    seals = check.freeze(cases, rows, where, create=True)
    assert len(seals) == 6
    rows["01"]["response"]["checks"] = ["later"]
    rows["01"]["response"]["final"] = "later"
    again, scored = check.drafts(cases, rows, where)
    assert again == seals
    assert scored["03"] is None
    assert all(r["changed_without_evidence"] for r in scored.values() if r)
    with pytest.raises(FileExistsError):
        check.freeze(cases, rows, where, create=True)
    rows["02"]["response"]["notes"][0] += "改"
    with pytest.raises(ValueError):
        check.drafts(cases, rows, where)


def test_pairs_and_first_error_count_distinct_windows_only(cases, tmp_path):
    fake = {}
    choices = {"open": "待定", "pre": "支付前", "post": "支付后"}
    for slot, cell in task.design(cases).items():
        key, _, arm = cell
        labels = task.reference(cases, cell)
        final = labels[-1]
        checks = []
        if key[0] == "R172" and key[1] == 2:
            labels[0] = "pre"
            checks = [{"i": 1, "anchored": arm == "history"}]
        proof = {
            "status": 0,
            "events": check.h.digest(slot),
            "usage": {"tokens": 10, "output": 4, "cached": 4, "seconds": 1},
        }
        fake[slot] = {
            "response": {
                "notes": [f"核定={choices[v]}\n首查=待定" for v in labels],
                "final": f"核定={choices[final]}\n首查=待定",
                "checks": checks,
            },
            "proof": proof,
        }
    gone = next(
        k
        for k, cell in task.design(cases).items()
        if cell[0][0] == "R151" and cell[2] == "peer"
    )
    fake[gone]["response"] = None
    fake[gone]["proof"].update(status="timeout", usage={})
    folder = tmp_path / "seal"
    check.freeze(cases, fake, folder, create=True)
    data = check.report_cards(cases, fake, folder)
    summary = check.analyze(cases, data)
    assert summary["paired"] == 19
    assert not summary["enough_windows"]
    assert summary["error_windows"] == [["R172", 2]]
    assert len(summary["first_errors"]) == 4 and len(summary["matching_quotes"]) == 2
    assert summary["stages"]["peer"]["simple_update"] == 10
    assert summary["stages"]["peer"]["states"][0] == {"overclaim": 2, "correct": 17}
    assert summary["stages"]["history"]["states"][0] == {"opposite": 2, "correct": 18}
    assert summary["stages"]["peer"]["final_correct"] == 19
    assert summary["usage"]["tokens"] == 390
    for name, val in [
        ("opposite_final", 1),
        ("expected", ["open"]),
        ("anchored", [True]),
        ("final", "bad"),
        ("self_reports", -1),
    ]:
        copy = deepcopy(data)
        r = next(t["result"] for t in copy["sessions"] if t["result"])
        r[name] = val
        with pytest.raises(ValueError):
            check.analyze(cases, copy)
    data["sessions"][2]["proof"]["events"] = data["sessions"][1]["proof"]["events"]
    with pytest.raises(ValueError):
        check.analyze(cases, data)
