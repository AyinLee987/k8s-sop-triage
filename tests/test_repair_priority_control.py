"""The published responses and the post-hoc control share only the frozen grader."""

import json

import repair_priority as trial
import repair_priority_control as control


def test_redacted_control_has_no_error_or_query_content_and_handles_swapped_pairs():
    for line in trial.packet("gap").splitlines()[2:]:
        item = json.loads(line.split(" ", 1)[1])
        public = control._strip(item)
        assert public["prefix_kinds"] in (["S", "S", "E", "E"], ["E", "E", "S", "S"])
        for row in item["calls"][:4]:
            row[1] = row[1][0] + "REDACTED"
        assert public == control._strip(item)
        initial, bad, retry = control.choose(public)
        if bad:
            swapped = control.choose(dict(public, prefix_kinds=public["prefix_kinds"][::-1]))
            assert swapped == [initial, 4 - bad, 6 - retry]


def test_recorded_choices_match_the_control_on_these_fixed_tasks():
    stats = control.compare()
    assert stats["identical_books"] == 3
    assert stats["initial"] == stats["correct"] == 12
    assert stats["right_pair"] == stats["reads"] == 8
    assert stats["stop"] == 4
    assert stats["invalid"] == stats["wrong"] == stats["loss"] == 0
