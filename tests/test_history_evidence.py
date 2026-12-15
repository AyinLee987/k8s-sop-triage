"""Synthetic transcripts only. Neither history may win by being read first."""

from copy import deepcopy

import pytest
from test_log_coverage import page, record
from test_redirect_history import hops
from test_redirect_review import example
from test_reported_series import record as arithmetic
from test_reported_series import root
from test_trajectory_draft import load, prepare_one
from test_trajectory_review import metric, sidecar_log, sidecar_record

from scripts.trajectory_draft import materialize
from triage import holmes_io, trajectory, wording


@pytest.fixture(params=["qualify", "log_limits", "cart_redirect"])
def evidence(request):
    """Keep the request, tool metadata and final answer fixed. Change one visible reply."""
    if request.param == "qualify":
        raw = sidecar_record()
        other = sidecar_record(metric(hit=0), sidecar_log())
    elif request.param == "log_limits":
        raw = record([page(omitted=77)])
        other = record([page()])
    else:
        raw = example()
        other = example(lines=hops())
    alternate = deepcopy(raw["messages"])
    assert alternate[1]["role"] == other["messages"][1]["role"] == "tool"
    alternate[1]["content"] = other["messages"][1]["content"]
    assert alternate != raw["messages"]
    return request.param, raw, alternate


@pytest.mark.parametrize("changed", ["messages", "conversation_history"])
def test_conflicting_replies_cannot_authorize_public_or_private_edits(tmp_path, evidence, changed):
    _, raw, alternate = evidence
    raw["conversation_history"] = deepcopy(raw["messages"])
    raw[changed] = alternate
    before = deepcopy(raw)
    assert holmes_io.problem(raw) == "invalid_history"
    assert trajectory.normalize(raw) == (0, [], False)
    assert trajectory.observation_events(raw) is None
    assert trajectory.parse_report(raw) is None
    src, batch, path = prepare_one(tmp_path, raw)
    packet = load(batch / "packets" / f"{path.parent.name}.json")
    trace = packet["trace"]
    assert trace["state"] == "abstain" and not trace["events"] and not trace["claims"]
    assert not load(path.with_name("baseline.json"))["edits"]
    candidate = load(path.with_name("candidate.json"))
    assert candidate["state"] == "unchanged" and candidate["suggested_answer"] is None
    assert not path.exists()
    assert wording.preview(raw, None) is None
    assert materialize(src, batch, tmp_path / "drafts") == {"reports": 0, "fields": 0, "files": {}}
    assert raw == before == load(src)


@pytest.mark.parametrize("alias", ["messages", "conversation_history", "both"])
def test_unambiguous_histories_preserve_supported_edits(tmp_path, evidence, alias):
    code, raw, _ = evidence
    if alias == "conversation_history":
        raw[alias] = raw.pop("messages")
    elif alias == "both":
        # JSON object key order has no evidentiary meaning.
        raw["conversation_history"] = [dict(reversed(m.items())) for m in deepcopy(raw["messages"])]
    assert holmes_io.problem(raw) is None
    assert trajectory.normalize(raw)[2]
    _, _, path = prepare_one(tmp_path, raw)
    edits = load(path.with_name("baseline.json"))["edits"]
    if code == "qualify":
        assert edits == [{"finding": 0, "decision": "qualify", "calls": [1, 2]}]
        assert load(path.with_name("candidate.json"))["state"] == "proposed"
        assert not path.exists()
    else:
        assert not edits
        draft = load(path)
        assert [edit["code"] for edit in draft["edits"]] == [code]
        assert wording.preview(raw, draft)["fields"]


@pytest.mark.parametrize("changed", ["messages", "conversation_history"])
def test_final_whitespace_cannot_choose_whether_to_rewrite_a_median(changed):
    raw = arithmetic(root())
    raw["conversation_history"] = deepcopy(raw["messages"])
    raw[changed][-1]["content"] += "\n"
    assert holmes_io.problem(raw) == "invalid_history"
    assert wording.preview(raw, None) is None
    # A lone transcript still uses the existing completion whitespace rule.
    raw.pop("conversation_history" if changed == "messages" else "messages")
    assert holmes_io.problem(raw) is None
    assert trajectory.parse_report(raw)["root_causes"] == [root()]
