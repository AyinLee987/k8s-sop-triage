"""R234. Only rejudge changed assignments and preserve rejected evidence."""

import pytest

from scripts import log_retry_revise as r


def test_keep_secondary_evidence_and_only_grade_changed_versions():
    source = [
        {"role": "primary", "mechanism": "前端配置项未变"},
        {"role": "secondary", "mechanism": "先前的请求失败"},
    ]
    paper = {
        "answer": "正文\n\n```json\n" + r.h.encode({"root_causes": source}) + "\n```",
        "list": source,
    }
    arm = {"O": [], "A": [], "D": [2], "E": [2]}
    key = next(iter(r.base.identities()))
    stage = r.revision_stage({key: paper}, {key: arm})
    assert list(stage.jobs.values()) == [[key, [2], 1], [key, [2], 2]]
    for msg in stage.prompts.values():
        assert r.t.edit.NOTE in msg and "先前的请求失败" in msg
    assert len(set(stage.prompts.values())) == 1
    with pytest.raises(ValueError):
        r.revision_stage({key: paper}, {key: {"O": [], "E": [1]}})


def test_exact_alerts_drive_number_only_move():
    valid = {"001": [2], "002": []}
    states = {"001": "complete", "002": "timeout"}
    cues = {"001": [{"section": "list", "index": 2}], "002": []}
    jobs = r.t.next_jobs(valid, cues)
    edits = {k: [] for k in jobs}
    expected = r.t.decisions(valid, cues, edits)
    packet = {
        "eligible": valid,
        "review": {"001": {"marks": [["list", 2, [0, 12, 24]], ["body", 0, None]]}},
        "editor": {k: {"marks": []} for k in jobs},
        "routes": expected,
    }
    assert r.routes_for(states, packet)["001"] == {"O": [], "A": [], "D": [], "E": [2]}
    packet["routes"]["001"]["E"] = []
    with pytest.raises(ValueError):
        r.routes_for(states, packet)


def test_replicates_keep_non_submission_in_denominator():
    states = dict.fromkeys(r.base.identities(), "timeout")
    eligible = {s: [] for s in states}
    routes = r.t.decisions(eligible, eligible, {})
    orig = {"papers": states, "grade": {}, "grade_timeout": [], "grade_ms": 0}
    result = r.summarize(
        orig,
        {
            "eligible": eligible,
            "routes": routes,
            "review": {},
            "editor": {},
            "regrade": {},
        },
    )
    assert result["changed_drafts"] == 0
    for rep in result["comparisons"]:
        for mark in rep["success"].values():
            assert len(mark["unscored"]) == 6 and mark["now"] == 0
    assert not r.revised_jobs(routes)


def test_side_effect_is_counted_when_one_gain_cancels_a_loss():
    ok = {"success": True}
    report = r.compare({"1": None, "2": ok, "3": None}, {"1": ok, "2": None, "3": None})
    assert report["base"] == report["now"] == 1
    assert report["loss"] == ["2"] and report["gain"] == ["1"]


def test_frozen_transfer_retains_all_six_and_one_materialized_change():
    result = r.check()
    assert result["changed_drafts"] == 1
    assert result["routes"]["002"] == {"O": [], "A": [], "D": [3], "E": [3]}
    assert all(
        read["now"] == 3 and not read["unscored"]
        for report in result["comparisons"]
        for metric in report.values()
        for read in metric.values()
    )
