"""Synthetic matched runs including earlier failures and interrupted reservations."""

import json

import pytest
import test_feedback_pair_inputs as source
from test_feedback_grading_groups import _grade
from test_grading_usage_binding import build, read
from test_make_grading_packet import write

from scripts import compare_grades, feedback_pairs

lab, packet_lab = source.lab, source.packet_lab


def test_retries_are_counted_once_and_only_complete_pairs_enter_the_sensitivity_check(lab, capsys):
    source.publish(lab, "private-left", source.NONE, repeats=4, prior={1: [7, 8], 2: [None]})
    source.publish(lab, "private-right", source.V2, repeats=4, prior={2: ["interrupted"], 3: [11]})
    key = build(lab, "private-right,private-left")
    path = _grade(lab, key)
    grades = read(lab / "blind/first.json")
    for grade in grades["runs"]:
        link = key[grade["run"]]
        if (link["tag"], link["repeat"]) in {("private-left", 1), ("private-left", 2), ("private-right", 4)}:
            grade["causes"][0].update(mechanism="没定", fate="机制没定")
            grade.update({"pass": False, "strict_pass": False, "verdict": "部分"})
    write(lab / "blind/first.json", grades)
    capsys.readouterr()
    feedback_pairs.main([path])
    output = capsys.readouterr().out
    assert "private-" not in output and "sha256" not in output
    result = json.loads(output)
    usage = result["usage"]
    compare_grades.main(["--usage-only", path])
    assert usage["groups"] == json.loads(capsys.readouterr().out)["groups"]
    first, second = usage["groups"][source.NONE], usage["groups"][source.V2]
    assert first["attempts"] == 7 and first["failed"] == 3 and first["jobs_retried"] == 2
    assert second["attempts"] == 6 and second["reserved"] == 1 and second["failed"] == 1
    assert first["final_tokens"] == second["final_tokens"] == 880
    assert first["known_tokens"] == 895 and second["known_tokens"] == 891
    assert first["complete_tokens"] is second["complete_tokens"] is None
    assert first["partial"] == 2 and second["partial"] == 1
    assert first["missing"] == second["missing"] == 1
    assert all(usage["retry_pairs"][field] == 1 for field in ("both", "left_only", "right_only", "neither"))
    assert result["events"]["pass"]["net"] == 1
    clean = usage["pass_without_retries"]
    assert clean["net"] == -1 and clean["left_only"] == 1 and clean["right"] == 0


@pytest.mark.parametrize("bind", [False, True])
def test_unbound_and_empty_sensitivity_are_distinct(lab, bind):
    source.publish(lab, "one", source.V1, prior={1: [0]})
    source.publish(lab, "two", source.V2)
    key = build(lab, "one,two", bind=bind)
    result = feedback_pairs.analyze(_grade(lab, key))
    assert result["events"]["pass"]["both"] == 1
    if bind:
        assert result["usage"]["pass_without_retries"] is None
        assert result["usage"]["retry_pairs"]["neither"] == 0
        assert result["usage"]["groups"][source.V1]["tokens_per_pass"] is None
        assert result["usage"]["groups"][source.V2]["tokens_per_pass"] == 220
    else:
        assert "usage" not in result


def test_full_sensitivity_equals_original_without_retries(lab):
    source.publish(lab, "one", source.V1, expose=True, repeats=2)
    source.publish(lab, "two", source.V2, repeats=2)
    key = build(lab, "one,two")
    report = feedback_pairs.analyze(_grade(lab, key, fail={"two"}))
    assert report["events"]["pass"] == report["usage"]["pass_without_retries"]
    assert report["usage"]["retry_pairs"]["neither"] == 2
    assert report["usage"]["groups"][source.V2]["tokens_per_pass"] is None
