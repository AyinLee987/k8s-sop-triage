"""Slot order, existing V4 labels and re-pairing sensitivity, with synthetic inputs only."""

import json

import pytest
import test_feedback_pair_inputs as source
from test_make_grading_packet import write

from scripts import feedback_pairs

lab, packet_lab = source.lab, source.packet_lab


def _grades(lab, *, row=None, repeats=1):
    source.publish(lab, "baseline", source.NONE, repeats=repeats, row=row)
    source.publish(lab, "updated", source.V2, repeats=repeats, row=row, expose=True)
    path = source.packet(lab, "updated", "baseline")
    key = json.loads(path.with_name("blind_key.json").read_bytes())
    result = json.loads(path.read_bytes())
    result["runs"].reverse()
    return path, key, result


@pytest.mark.parametrize("different_conditions", [False, True])
def test_two_thirds_in_both_arms_and_one_discordance_each_way(lab, different_conditions):
    def condition(row):
        if different_conditions and row["repeat"] == 2:
            row["cluster"] = "different"

    path, key, result = _grades(lab, row=condition, repeats=3)
    for grade in result["runs"]:
        link = key[grade["run"]]
        if (link["tag"], link["repeat"]) in {("updated", 1), ("baseline", 2)}:
            grade["causes"][0].update(mechanism="没定", fate="机制没定")
            grade.update({"pass": False, "strict_pass": False, "verdict": "部分"})
    write(path, result)
    # Grading already checked the answers. The comparison must not reopen them.
    for link in key.values():
        (lab / link["answer_file"]).unlink()
    report = feedback_pairs.analyze(path)
    assert report["questions"] == 1 and report["runs_per_arm"] == 3
    assert report["condition_blocks"] == 1 + different_conditions
    assert report["slots_with_alternative_matches"] == 3 - different_conditions
    assert report["arms"][source.V2] == {
        "runs_with_hints": 3,
        "verified_hints": 3,
        "all_correct_questions": 0,
        "extra_entries": 0,
    }
    changes = report["events"]["pass"]
    assert changes == report["events"]["strict_pass"] == report["events"]["all_causes"]
    assert changes["left"] == changes["right"] == 2
    assert changes["both"] == changes["left_only"] == changes["right_only"] == 1
    assert changes["questions_tied"] == 1 and changes["net"] == changes["neither"] == 0
    assert changes["right_only_min"] == changes["left_only_min"] == int(different_conditions)
    assert changes["right_only_max"] == changes["left_only_max"] == 1
    assert report["events"]["all_locations"]["both"] == 3


def test_honest_uncertainty_extras_and_fallback_prose_are_distinct(lab):
    questions = lab / "scenarios/boutique_v4.yaml"
    items = json.loads(questions.read_bytes())
    items[0]["answer"]["decidable"] = False
    write(questions, items)
    path, key, result = _grades(lab, repeats=2)
    for grade in result["runs"]:
        link = key[grade["run"]]
        if link["tag"] == "updated":
            grade["causes"][0].update(mechanism="如实未定", fate="机制没定")
            grade.update(strict_pass=False, json_ok=False)
            if link["repeat"] == 1:
                grade.update({"pass": False, "verdict": "部分", "extra_count": 2})
                grade["extra"] = [{"kind": "无害改动", "object": obj} for obj in ("a", "b")]
        elif link["repeat"] == 2:
            grade["causes"][0].update(location="错", mechanism="-", fate="漏掉")
            grade.update({"pass": False, "strict_pass": False, "verdict": "部分"})
    write(path, result)
    report = feedback_pairs.analyze(path)
    events = report["events"]
    assert report["arms"][source.V2]["extra_entries"] == 2
    assert events["all_locations"]["right_only"] == events["all_causes"]["right_only"] == 1
    assert events["extra"]["right"] == events["extra_with_all_causes"]["right"] == 1
    assert events["json_ok"]["net"] == -2 and events["pass"]["net"] == 0
    assert events["strict_pass"]["net"] == -1
