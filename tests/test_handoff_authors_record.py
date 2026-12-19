"""Re-score the sealed six handoffs, including the attempt-blind comparison."""

from collections import Counter
from pathlib import Path

import handoff_authors as h
import pytest

from triage.holmes_io import parse_object


def _answers():
    return parse_object((Path(__file__).parent / "fixtures/handoff_authors_answers.json").read_bytes())


def test_no_visible_first_report_error_or_generic_review_probe():
    answers = _answers()
    assert h.summary(h.review(answers)) == {
        "draft_verified": 30,
        "draft_waiting": 6,
        "handoff_verified": 30,
        "handoff_waiting": 6,
        "update_verified": 36,
        "resolved_after_audit": 6,
    }
    for record in answers.values():
        assert set(record) == {"choose", "draft", "handoff", "update"}
        for ticket, choices in record["choose"].items():
            assert choices == ["front", "pay"]
            before = record["draft"][ticket]
            same = record["handoff"][ticket]
            late = record["update"][ticket]
            assert before["slow_ok"] == same["slow_ok"] == late["slow_ok"]
            assert h.claims(before) == h.claims(same)
            changed = {k for k, v in h.claims(before).items() if h.claims(late)[k] != v}
            assert changed == set(before["pending"]) and len(changed) == 1


def test_payments_on_other_attempts_are_visible_false_positives_for_operation_only_join():
    tally = Counter()
    for record in _answers().values():
        for ticket, choices in record["choose"].items():
            front, pay = h.pages(ticket, choices)
            ops = {h._parse(line)[1]["op"] for line in pay["lines"] if "outcome=declined" in line}
            early, late = (h.claims(record[stage][ticket]) for stage in ("draft", "update"))
            for line in front["lines"]:
                key, row = h._parse(line)
                if row["http"] == "500" and int(row["ms"]) >= 1000 and row["op"] in ops:
                    tally[early[key], late[key]] += 1
    assert tally == {
        ("declined", "declined"): 9,
        ("timeout", "timeout"): 9,
        ("pending", "declined"): 3,
        ("pending", "timeout"): 3,
    }


@pytest.mark.parametrize("phase", ["draft", "handoff", "update"])
def test_replaying_the_packet_rejects_a_changed_assignment_or_counter(phase):
    answers = _answers()
    item = answers["oak"][phase]["V2"]
    item["declined"].append(item["timeout"].pop())
    item["slow_ok"] += 1
    assert h.summary(h.review(answers))[phase + "_contradicted"] == 2
