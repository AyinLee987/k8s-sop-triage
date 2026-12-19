"""Keep counts by investigation, source and action position distinct."""

import json

import pytest
from test_decision_scope import _scenario
from test_decision_series import EXACT, _pending, root
from test_drift_example import _demo
from test_drift_first_verified import _example
from test_drift_selectors import _bad
from test_endpoint_query import BAD_IP, IP, query
from test_tool_localization_query import _raw

from scripts import decision_drift as cli
from triage import decision_drift


def test_entire_investigation_can_have_draft_evidence_after_an_earlier_reply_only_error():
    later = _raw([query(IP, err=BAD_IP)], [_bad()])["messages"]
    h, answer = _scenario(True)
    review = h + [{"role": "assistant", "content": json.dumps(answer)}]
    final = [{"role": "user", "content": "private"}, _pending(root(explains=EXACT))]
    rows = [_example()["messages"], later, review, final, later]
    doc = {"records": [decision_drift.locate(m, compacted=False) for m in rows], "checked_prefixes": False}
    out = cli._verified_counts(doc)
    assert (out["located"], out["runs"], out["tied_first_runs"]) == (4, 5, 1)
    assert out["first"] == {
        "runs_with_draft": 2,
        "runs_reply_only": 2,
        "actions": 5,
        "tool_draft": 1,
        "tool_reply": 3,
        "answer": 1,
    }
    assert out["all"] == {
        "runs_with_draft": 4,
        "runs_reply_only": 0,
        "actions": 7,
        "tool_draft": 3,
        "tool_reply": 3,
        "answer": 1,
    }
    assert "private" not in str(out) and "records" not in out


def test_mixed_tie_counts_once_even_if_the_reply_only_action_was_issued_first(tmp_path):
    data = _example()
    flags = ["--first-verified", "--counts-only"]
    before = json.loads(_demo(tmp_path, *flags, "--json", "--through-turn", "1", data=data))
    assert before["through_turn"] == 1 and before["checked_prefixes"]
    assert not before["tied_first_runs"] and before["first"]["tool_reply"] == 0
    after = json.loads(_demo(tmp_path, *flags, "--json", data=data))
    assert (
        after["first"]
        == after["all"]
        == {
            "runs_with_draft": 1,
            "runs_reply_only": 0,
            "actions": 2,
            "tool_draft": 1,
            "tool_reply": 1,
            "answer": 0,
        }
    )
    assert after["tied_first_runs"] == 1
    assert "共 2 个动作" in _demo(tmp_path, *flags, data=data)


@pytest.mark.parametrize(
    "args",
    [
        [],
        ["--first-verified", "--followup"],
        ["--first-verified", "--after-replies", "1"],
        ["--first-verified", "--trace-evidence"],
    ],
)
def test_refuse_mixed_displays_before_reading_any_input(args):
    with pytest.raises(SystemExit) as err:
        cli.main(["--stdin", "--counts-only", *args])
    assert err.value.code == 2
