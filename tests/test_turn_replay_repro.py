"""Exercise the prefix experiment without resolving or reading any saved run."""

import json
from copy import deepcopy
from pathlib import Path

import pytest
from test_query_visibility import ERRORS, _record
from test_trajectory_review import sidecar_record
from test_turn_replay import empty, parallel

from scripts import turn_replay_repro as repro
from triage import holmes_io, turn_replay


def cohort(monkeypatch, *records):
    paths = [Path(f"private-trace-{n}") for n in range(len(records))]

    def sources(source):
        assert source is repro.trajectory_cost.DEFAULT
        return paths

    monkeypatch.setattr(repro.trajectory_cost, "sources", sources)
    monkeypatch.setattr(holmes_io, "read_response", dict(zip(paths, records, strict=True)).__getitem__)


def test_full_echo_checked_without_mutating_either_history(monkeypatch):
    raw = empty()
    raw["conversation_history"] = deepcopy(raw["messages"])
    original = deepcopy(raw)
    cohort(monkeypatch, raw)
    assert repro.reproduce() == {
        "version": 1,
        "counts": {
            "runs": 1,
            "turns": 2,
            "calls": 1,
            "verified": 1,
            "unverified": 0,
            "conflict": 0,
            "prefix_checks": 2,
            "request_checks": 2,
            "response_checks": 1,
            "mixed_turns": 0,
            "future_requests_replaced": 0,
            "future_responses_replaced": 1,
            "finals_replaced": 2,
            "archive_results_replaced": 1,
        },
    }
    assert raw == original and raw["messages"] is not raw["conversation_history"]


def test_mixed_and_parallel_replace_only_the_correct_positions(monkeypatch):
    raw = parallel("cartservice-private")
    raw["tool_calls"].reverse()
    original = deepcopy(raw)
    cases = []
    project = turn_replay.project

    def observe(copy, trace):
        if copy["result"] != original["result"]:
            cases.append(copy)
        return project(copy, trace)

    monkeypatch.setattr(turn_replay, "project", observe)
    totals = repro.check(raw)
    assert totals["request_checks"] == 2 + 3 + 3
    assert totals["response_checks"] == 0 + 2 + 3
    assert totals["mixed_turns"] == 1
    assert totals["future_requests_replaced"] == 1
    assert totals["future_responses_replaced"] == 3 + 1
    assert totals["verified"] == 1 and totals["unverified"] == 2
    assert len(cases) == 3
    for turn, case in enumerate(cases, 1):
        messages = case["messages"]
        assert messages[0] == original["messages"][0]
        assert messages[-1]["content"] == case["result"]
        for index, available in ((1, 2), (2, 2), (4, 3)):
            old = original["messages"][index]
            assert (messages[index]["content"] == old["content"]) == (turn >= available)
            assert messages[index]["tool_call_id"] == old["tool_call_id"]
        sent = messages[3]["tool_calls"][0]
        old = original["messages"][3]["tool_calls"][0]
        assert sent["id"] == old["id"] and sent["function"]["name"] == old["function"]["name"]
        assert (sent["function"]["arguments"] == old["function"]["arguments"]) == (turn >= 2)
    assert raw == original


def test_delayed_reply_does_not_appear_at_request_turn_plus_one():
    raw = sidecar_record()
    messages = raw.pop("messages")
    messages[1], messages[2] = messages[2], messages[1]
    raw["conversation_history"] = messages
    counts = repro.check(raw)
    assert counts["request_checks"] == 1 + 2 + 2
    assert counts["response_checks"] == 0 + 0 + 2
    assert counts["future_responses_replaced"] == 4
    assert counts["mixed_turns"] == 0


@pytest.mark.parametrize("leak", ["reply", "request", "terminal", "archive", "annotation", "type", "order"])
def test_accepting_a_leaky_projection_is_not_a_vacuous_pass(monkeypatch, leak):
    raw = parallel("cartservice-private")
    project = turn_replay.project

    def contaminated(copy, trace):
        result = project(copy, trace)
        events = result["events"]
        messages = copy["messages"]
        if leak == "reply":
            # On turn 1 the same batch has already been requested, but no reply is visible.
            events[1]["target"] = 1 if messages[2]["content"] == raw["messages"][2]["content"] else 2
        elif leak == "request":
            # Turn 2's unissued arguments taint a turn 1 request.
            if messages[3]["tool_calls"] != raw["messages"][3]["tool_calls"]:
                events[1]["filtered"] = True
        elif leak == "terminal":
            if copy["result"] != raw["result"]:
                events[1]["response"] = "verified"
        elif leak == "archive":
            if copy["tool_calls"][1]["result"] != raw["tool_calls"][1]["result"]:
                events[0]["window_s"] += 1
        elif leak == "annotation":
            if "status" in trace["events"][0]:
                events[0]["requested_window_s"] += 1
        elif leak == "type":
            # True and 1 compare equal in Python. The replay contract distinguishes them.
            if messages[4]["content"] != raw["messages"][4]["content"]:
                events[0]["query_facts"] = {"count": True}
            else:
                events[0]["query_facts"] = {"count": 1}
        elif leak == "order" and messages[4]["content"] != raw["messages"][4]["content"]:
            events.reverse()
        return result

    monkeypatch.setattr(turn_replay, "project", contaminated)
    with pytest.raises(ValueError, match="inconclusive"):
        repro.check(raw)


def test_cli_emits_counts_only_and_never_overwrites(monkeypatch, tmp_path, capsys):
    first = _record("jq", ERRORS["jq"], header="full")
    second = empty()
    second["messages"][1]["content"] = "tool_call_metadata={"
    cohort(monkeypatch, first, second)
    path = tmp_path / "new.json"
    assert repro.main(["--out", str(path)]) == 0
    saved = path.read_bytes()
    result = json.loads(saved)
    counts = result["counts"]
    assert result.keys() == {"version", "counts"} and result["version"] == 1
    assert all(type(value) is int for value in counts.values())
    assert counts["runs"] == 2 and counts["conflict"] == 1
    assert counts["calls"] == counts["archive_results_replaced"] == 4
    assert counts["turns"] == counts["prefix_checks"] == counts["finals_replaced"] == 6
    assert json.loads(capsys.readouterr().out) == counts
    assert not any(s in saved for s in (b"private", b"NEVER_EXPORT", b"Cannot index", b"tokens"))
    with pytest.raises(SystemExit):
        repro.main(["--out", str(path)])
    assert path.read_bytes() == saved


def test_incomplete_later_run_leaves_no_partial_output(monkeypatch, tmp_path, capsys):
    bad = empty()
    bad["num_compactions"] = 1
    cohort(monkeypatch, empty(), bad)
    path = tmp_path / "private-output.json"
    with pytest.raises(SystemExit) as exc:
        repro.main(["--out", str(path)])
    assert exc.value.code == 2 and not path.exists()
    output = capsys.readouterr()
    assert not output.out and "private" not in output.err


def test_no_source_override_or_unexpected_data_access(monkeypatch, tmp_path, capsys):
    monkeypatch.setattr(repro.trajectory_cost, "sources", lambda _: pytest.fail("unexpected read"))
    with pytest.raises(SystemExit):
        repro.main(["--source", "somewhere", "--out", str(tmp_path / "no.json")])
    assert "somewhere" not in capsys.readouterr().err
