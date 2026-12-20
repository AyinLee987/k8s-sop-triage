from collections import Counter

from scripts import cart_changing_logs as lab


def test_expected_axes_and_errors():
    outcomes = Counter()
    for case in lab.CASES.values():
        solved = lab.compare(case)
        if solved is None:
            continue
        complete = case.gap[1:] == (0, 0)
        assert solved["row_content"] == complete
        outcomes["checked"] += 1
        for k, v in solved.items():
            outcomes[k] += int(v != complete)
    assert outcomes == {"checked": 17, "page_sum": 7, "request_id": 2, "whole_input": 3, "row_content": 0}


def test_id_unchanged_with_different_result_and_with_same_application_log():
    for k in ("moved_clock", "changed_status"):
        decision = lab.compare(lab.CASES[k])
        assert decision["request_id"] and not decision["row_content"]
    assert lab.line("a")[1] == lab.line("t")[1] and lab.line("a")[0] != lab.line("t")[0]
    assert lab.line("a")[1] != lab.line("s")[1] and lab.line("a")[0] == lab.line("s")[0]


def test_same_first_request_and_second_read_are_not_proof():
    a, b = (lab.CASES[k] for k in ("stable", "replaced"))
    assert a.first.case().include == b.first.case().include
    assert a.first.displayed == b.first.displayed == ""
    assert a.second == b.second and lab.compare(a)["row_content"] and not lab.compare(b)["row_content"]


def test_duplicate_is_conservative_and_unchanged_input_is_not_required():
    assert lab.compare(lab.CASES["same_twice"])["page_sum"]
    for k in ("same_twice", "split_duplicate", "repeat_visible"):
        assert not lab.compare(lab.CASES[k])["row_content"]
    assert lab.compare(lab.CASES["both_copies"])["row_content"]
    for k in ("previous_now", "complement", "noise"):
        decision = lab.compare(lab.CASES[k])
        assert decision["row_content"] and not decision["whole_input"]


def test_no_opportunity_is_not_in_the_denominator():
    assert lab.compare(lab.CASES["no_original"]) is None
    assert lab.compare(lab.CASES["already"]) is None
