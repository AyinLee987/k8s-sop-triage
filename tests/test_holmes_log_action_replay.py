"""Checks for the archived worker replies and for the two independent replay modes."""

import json

import holmes_log_action_replay as experiment
import pytest

lab = experiment.lab


def test_initial_drafts_and_finals_do_not_show_a_correction():
    result = experiment.replay()
    for key in ("ordinary", "status"):
        arm = result[key]
        assert arm["jobs"] == arm["draft_correct"] == arm["correct_final"] == 8
        assert arm["initial_reads"] == 13
        assert arm["proven_final"] == arm["attainable"] == 7
        assert arm["held"] == 1
        assert arm["fixed"] == arm["wrong_after_unchanged_target"] == arm["unsupported_final"] == 0
        assert result["reference"][key]["B"] == {"reads": 16, "answerable": 7}
    assert result["reference"]["ordinary"]["-"] == {"reads": 0, "answerable": 1}
    assert result["reference"]["status"]["-"] == {"reads": 0, "answerable": 4}
    assert result["ordinary"]["reads"] == 13
    assert result["status"]["reads"] == 9
    assert result["status"]["worse"] == result["status"]["overlooked_new_proof"] == 1
    assert result["status"]["reads_when_decided"] == result["status"]["new_information"] == 2
    assert result["paired"] == {"gained": 0, "lost": 0, "more": 0, "less": 2, "same": 6}
    assert result["unique_delivery"] == {"ordinary": 8, "status": 7, "changed_in_status": 1}


def test_changed_action_and_wrong_receipt_are_detected(tmp_path):
    archive = json.loads(experiment.DATA.read_text(encoding="utf-8"))
    rows = archive["rows"]
    rows[0]["last"] = "Y"
    path = tmp_path / "edited.json"
    path.write_text(json.dumps(archive), encoding="utf-8")
    with pytest.raises(ValueError):
        experiment.replay(path=path)
    cases = [(str(i), "note", lab.recorded(j)[1]) for i, j in enumerate(lab.JOBS)]
    for row, (i, status) in zip(rows, lab.assignment().values(), strict=True):
        start, review, receipts = lab.text(cases[i], status)
        row["sha256"] = lab.digest(start, review, receipts[row["review"][-1]])
    experiment.verify_delivery(rows, cases)
    changed = next(r for r in rows if r["review"] != r["first"])
    changed["review"] = changed["first"]
    with pytest.raises(ValueError):
        experiment.verify_delivery(rows, cases)
