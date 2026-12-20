"""All synthetic examples here use inert strings. Never execute content."""

from fractions import Fraction
from itertools import combinations

import pytest

from scripts import agentdebugx_receipts as study

OK = "exitcode: 0 (execution succeeded)\nCode output: "
FAIL = "exitcode: 1 (execution failed)\nCode output: "
BLOCK = "```python\nexample\n```"


def message(output, agent="author"):
    return {"agent_name": agent, "output": output}


def call(output, agent="author"):
    return [message(BLOCK, agent), message(output, "Computer_terminal")]


def test_no_gap_or_ambiguous_terminal():
    assert not study.receipts([message(BLOCK), message("ask"), message(FAIL, "Computer_terminal")])
    assert not study.receipts(call(OK, "Computer_terminal"))
    assert not study.receipts([message(BLOCK), message(FAIL, "other")])
    assert not study.receipts([message("unclosed\n```\nexample"), message(OK, "Computer_terminal")])
    assert not study.receipts([message("```\n     \n```"), message(OK, "Computer_terminal")])


@pytest.mark.parametrize(
    "bad",
    [
        None,
        [],
        "exitcode: 0 (execution failed)\nCode output: x",
        "exitcode: 1 (execution succeeded)\nCode output: x",
        "exitcode: 1 (execution failed)\n",
        "log " + OK,
        "output",
    ],
)
def test_malformed_ignored(bad):
    assert study.receipts(call(bad)) == []


def test_associate_prior_code_preserve_zero_and_look_for_same_speaker():
    found = study.receipts(call(OK + " \n") + call(FAIL + "some partial output") + call(OK + "text", "other"))
    assert [r.status for r in found] == ["empty", "failed", "output"]
    assert study.choices(found) == {
        "any": 0,
        "failed": 2,
        "empty": 0,
        "zero": 0,
        "sender": 0,
        "fallback": 0,
        "response": 1,
    }
    assert not study.later_output(found)
    assert study.later_output(study.receipts(call(FAIL) + call(OK + "0\n")))


def test_normal_output_can_still_be_wrong():
    found = study.receipts(call((OK + "False").replace("\n", "\r\n")))
    picks = study.choices(found)
    assert picks["sender"] is picks["response"] is None
    assert picks["fallback"] == 0
    assert not study.permuted(found)


def test_first_warning_expectation_matches_exhaustive_relabelling():
    for n in range(1, 9):
        for k in range(1, n + 1):
            seq = [study.Pair(i * 2, "name", "empty" if i < k else "output") for i in range(n)]
            first = [min(order) for order in combinations(range(n), k)]
            expected = {i * 2: Fraction(first.count(i), len(first)) for i in set(first)}
            assert study.permuted(seq) == expected


def test_do_not_count_abstention_as_no_change_or_as_wrong_step():
    rows = []
    for gold, events in [
        (2, call(OK + "x") + call(FAIL)),
        (0, call(OK + "x") + call(FAIL)),
        (0, call(OK + "x")),
        (1, []),
    ]:
        seq = study.receipts(events)
        rows.append(
            {
                **study.choices(seq),
                "shuffle": study.permuted(seq),
                "heuristic": None,
                "later": False,
                "overlap": False,
                "gold": gold,
            }
        )
    report = study.summarize(rows)
    assert report["all"]["exact"]["sender"] == {"hit": 1, "wrong": 1, "abstain": 2}
    assert report["all"]["exact"]["fallback"] == {"hit": 2, "wrong": 1, "abstain": 1}
    assert report["all"]["lost_to_abstention"] == 1
    assert report["all"]["changed_from_any"] == 2
    assert report["same_support"]["gained"] == report["same_support"]["lost"] == 1
    assert report["can_shuffle"]["expected_hits"] == "1"
    assert report["later_output"]["n"] == 0


def test_fence_sensitivity_does_not_change_the_primary_rule():
    def example(code):
        return [message(code), message(FAIL, "Computer_terminal")]

    indented = example("  ```python\n  example\n  ```")
    inline = example("```one```\ntext\n```two```")
    assert not study.receipts(indented)
    assert study.receipts(indented, study._INDENTED)
    assert not study.receipts(inline, study._INDENTED)
    assert study.receipts(inline, study._BROAD)
