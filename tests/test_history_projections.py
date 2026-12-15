"""Only synthetic histories. Context accounting and in-memory replays must agree on one transcript."""

import json
import subprocess
import sys
from collections import Counter
from copy import deepcopy
from pathlib import Path

import pytest
from test_log_arguments import trace
from test_log_feedback import Call
from test_trajectory_cost import SECRET, fixture, result
from test_visible_failures import logs, pair, record

from experiments.log_sample import claim_replay
from scripts import log_feedback_repro as feedback
from scripts import trajectory_cost as cost
from triage.trajectory import review


def aliases(raw, mode):
    other = deepcopy(raw["messages"])
    raw["conversation_history"] = other
    if mode == "history":
        del raw["messages"]
    elif mode == "chat":
        raw["analysis"] = raw.pop("result")
        raw["messages"] = []
    elif mode == "both":
        other[0] = dict(reversed(list(other[0].items())))
    return raw


@pytest.mark.parametrize("mode", ["history", "both"])
def test_exposure_counts_once_without_requiring_a_diagnosis(mode):
    baseline = fixture([result(size=10)], [result(size=12)])
    raw = aliases(deepcopy(baseline), mode)
    assert "result" not in raw
    expected = cost.audit(baseline)
    assert expected[0]["tool_exposure"] == 32
    assert cost.audit(raw) == expected


@pytest.mark.parametrize("field", ["messages", "conversation_history"])
@pytest.mark.parametrize("count", [40, 10.0])
def test_conflicting_exposure_cannot_pollute_shared_totals(field, count):
    raw = aliases(fixture([result(name="fetch_skill", size=10)]), "both")
    raw[field][3]["token_count"] = count
    skills = Counter()
    with pytest.raises(ValueError, match="history"):
        cost.audit(raw, shared_skills=skills)
    assert not skills and raw["total_tokens"] == 122


def test_standalone_audit_rejects_shadowed_history_before_publishing(tmp_path):
    raw = aliases(fixture([result()]), "history")
    path = tmp_path / cost.FILES[0]
    out = tmp_path / "report"
    cmd = [sys.executable, "-B", "-S", str(Path(cost.__file__).resolve()), str(path), "--out", str(out)]
    # A last-key-wins decoder would silently publish an apparently valid result.
    path.write_text('{"conversation_history":null,' + json.dumps(raw)[1:], encoding="utf-8")
    failed = subprocess.run(cmd, cwd=tmp_path, capture_output=True, check=False)
    assert failed.returncode == 2 and not out.exists()
    assert SECRET.encode() not in failed.stderr and not failed.stdout
    path.write_text(json.dumps(raw), encoding="utf-8")
    ok = subprocess.run(cmd, cwd=tmp_path, capture_output=True, check=True)
    assert json.loads(ok.stdout)["usage"]["tool_exposure"] == 10
    assert SECRET.encode() not in ok.stdout


def feedback_record():
    raw = trace(later=[])
    raw["num_compactions"] = 0
    raw["messages"][1]["name"] = "fetch_pod_logs"
    return raw


@pytest.mark.parametrize("mode", ["history", "both", "chat"])
def test_feedback_replay_preserves_source_and_matches_one_hint(mode):
    baseline = feedback_record()
    raw = aliases(deepcopy(baseline), mode)
    saved = deepcopy(raw)
    audited = feedback.audit(raw, Call)
    assert audited == feedback.audit(baseline, Call)
    assert len(audited["hints"]) == 1
    assert raw == saved


@pytest.mark.parametrize("mode", ["history", "both", "chat"])
def test_only_existing_populated_aliases_get_the_new_claim(mode):
    raw = aliases(record([logs(*pair())], obj="frontend", why="仅核对了前端日志"), mode)
    before = deepcopy(raw)
    projected = claim_replay.substitute(raw, claim_replay.CASES["paired"])
    assert projected.keys() == raw.keys() and raw == before
    key = "analysis" if mode == "chat" else "result"
    assert projected[key] != raw[key]
    for field in ("messages", "conversation_history"):
        if raw.get(field):
            assert projected[field][:-1] == raw[field][:-1]
            assert projected[field][-1]["content"] == projected[key]
        else:
            assert projected.get(field) == raw.get(field)
    assert claim_replay._check(projected, review(raw))["count"] == 1


@pytest.mark.parametrize("field", ["messages", "conversation_history"])
@pytest.mark.parametrize("change", ["reply", "final"])
def test_no_replay_repairs_an_existing_conflict_by_overwriting_it(field, change):
    raw = aliases(feedback_record(), "both")
    raw[field][1 if change == "reply" else -1]["content"] += "\n"
    saved = deepcopy(raw)
    with pytest.raises(ValueError):
        feedback.audit(raw, Call)
    with pytest.raises(ValueError):
        claim_replay.substitute(raw, "日志无错误")
    assert raw == saved
