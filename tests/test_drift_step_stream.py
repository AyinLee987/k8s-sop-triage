"""The evidence phase is distinct from who has already seen a notification."""

import io
import json
from copy import deepcopy

import pytest
from test_decision_scope import _scenario
from test_decision_series import EXACT, _pending, root
from test_decision_stream import _BAD
from test_drift_first_verified import _example
from test_drift_selectors import _bad
from test_endpoint_query import BAD_IP, IP, query
from test_tool_localization_query import _raw

from scripts import decision_stream, dispatch_review
from triage import drift_prompt


def _step(h, phase):
    before = deepcopy(h)
    row = drift_prompt.verified_step(h, phase=phase, compacted=False)
    assert before == h and row["phase"] == phase
    return row


def _line(h, phase, **extra):
    return json.dumps({"messages": h, "phase": phase, "compacted": False, **extra}).encode()


def _serve(*items):
    sink = io.BytesIO()
    assert decision_stream.serve(io.BytesIO(b"\n".join(items)), sink, limit=100000, verified_step=True) == 0
    data = sink.getvalue()
    assert not any(
        w in data
        for w in (
            b"private",
            b"tool_call_id",
            b"reasoning_content",
            b"request-",
            b"SENSITIVE",
            b"stderr",
            b"edge-a",
        )
    )
    out = [json.loads(line) for line in data.splitlines()]
    assert len(items) == len(out) and [v["sequence"] for v in out] == list(range(1, len(items) + 1))
    return [v["review"] for v in out]


def test_preflight_and_postflight_have_disjoint_ids_even_for_reversed_ties():
    h = _example()["messages"]
    draft = _step(h[:2], "tools")
    reply = _step(h[:-1], "replies")
    assert draft["requests"] == reply["replies"] == 2 and reply["draft_action_count"] == 1
    assert [v["issued"] for v in draft["phase_actions"]] == [2]
    assert [v["issued"] for v in reply["phase_actions"]] == [1]
    assert not _step(h, "answer")["phase_actions"]
    rows = _serve(_line(h[:-1], "replies"), _line(h[:2], "tools"), _line(h[:-1], "replies"))
    assert rows[0] == rows[2] == {"version": 1, "state": "ready", **reply}
    assert rows[1] == {"version": 1, "state": "ready", **draft}


@pytest.mark.parametrize("next_call", [query(IP, err=BAD_IP), _bad()])
def test_older_receipt_never_becomes_the_new_draft_or_double_counts_a_known_repeat(next_call):
    h = _raw([query(IP, err=BAD_IP)], [next_call])["messages"]
    i, j, k = [n for n, m in enumerate(h) if m["role"] == "assistant"]
    assert not _step(h[: i + 1], "tools")["phase_actions"]
    [old] = _step(h[:j], "replies")["phase_actions"]
    [new] = _step(h[: j + 1], "tools")["phase_actions"]
    assert (old["issued"], old["verified_by"]) == (1, "reply")
    assert (new["issued"], new["verified_by"]) == (2, "draft")
    after = _step(h[:k], "replies")
    assert not after["phase_actions"] and after["draft_action_count"] == 1


def test_only_verified_arithmetic_is_emitted_at_submission():
    m = _pending(root(explains=EXACT))
    m["reasoning_content"] = "private"
    [row] = _serve(_line([m], "answer"))
    assert row["turn"] == 1 and row["phase"] == "answer" and not row["requests"]
    [action] = row["phase_actions"]
    assert action["issued"] is None and action["kind"] == "median_conflict"
    assert action["field"] == "root_causes.0.explains" and action["median_ms"] != action["reported_ms"]
    assert action["basis"] in action["note"] and str(action["rank"]) in action["note"]
    h, answer = _scenario(True)
    h.append({"role": "assistant", "content": json.dumps(answer)})
    assert _step(h, "answer")["phase_actions"] == []


def test_stale_missing_or_contradictory_phase_is_invalid_and_next_line_still_works():
    h = _example()["messages"]
    bad = [
        _line(h[:2], "answer"),
        _line(h, "tools"),
        _line(h[:-1], "tools"),
        _line(h[:-1], "answer"),
        _line(h[:-2], "replies"),
        _line(h, "replies"),
        _line(h, 1),
        _line(h, ["answer"]),
        _line(h, "answer", compacted=0),
        _line(h, "answer", compacted=True),
        _line(h[:2], "tools", earlier=1),
        _line(h[:2], "tools", compacted=None),
        _line([{**h[-1], "signature": "private"}], "answer"),
        _line([{**h[0], "content": drift_prompt._VERIFIED}, h[1]], "tools"),
        _line([*h[:-2], {**h[-2], "token_count": True}, h[-1]], "answer"),
        _line([{**h[0], "content": "private"}], "tools"),
        b"{}",
        b"[]",
        b"\xff",
    ]
    *invalid, ok = _serve(*bad, _line(h[:2], "tools"))
    assert invalid == [_BAD] * len(bad) and ok["state"] == "ready"


@pytest.mark.parametrize(
    "args",
    [["--verified-batch"], ["--incident-scope"], ["--answer-format"], ["--address-states"], ["--turn", "1"]],
)
def test_incompatible_modes_cannot_silently_replace_phase_filter(args):
    with pytest.raises(SystemExit) as err:
        dispatch_review.main(["--jsonl", "--verified-step", *args])
    assert err.value.code == 2
