"""Verify the opt-in feedback simulation without third-party packages, datasets or network."""

import json
from copy import deepcopy
from types import SimpleNamespace

import pytest
from test_endpoint_feedback import CASES, Call, Result, metadata
from test_endpoint_query import IP, PRIVATE, history, query

from scripts import endpoint_feedback_repro as replay
from triage import endpoint_feedback as feedback


class Serializer(Call):
    @classmethod
    def model_validate(cls, saved):
        return cls(saved["tool_call_id"], saved["tool_name"], Result(**saved["result"]))


def original(*turns):
    raw = history(*deepcopy(turns))
    raw["prompt_version"] = "v4"
    replies = {m["tool_call_id"]: m for m in raw["messages"] if m["role"] == "tool"}
    for saved in raw["tool_calls"]:
        call = Serializer.model_validate(saved)
        replies[call.tool_call_id].update(call.to_llm_message())
    return raw


def test_replay_aligns_permuted_parallel_replies_and_defers_next_query():
    first = CASES[0][0]
    second = CASES[2][0]
    raw = original([first, second], [query(IP)])
    snapshot = deepcopy(raw)
    result = replay.audit(raw, Serializer)
    assert raw == snapshot
    assert result["messages"] == 3
    a, b = result["hints"]
    assert [a["call"], b["call"]] == [1, 2]
    assert a["visible_from"] == b["visible_from"] == 2
    assert a["next_query"] == b["next_query"] == {"call": 3, "turn": 2}
    assert a["later_turns"] == b["later_turns"] == 2
    for row, hint in ((a, feedback.ADDRESS), (b, feedback.PORTS)):
        added = len(json.dumps({feedback.KEY: hint}).encode("utf8"))  # remove braces, add comma and space
        assert row["added_bytes"] == added
    assert PRIVATE not in json.dumps(result)


@pytest.mark.parametrize("both", [True, False])
def test_both_aliases_are_reconstructed_without_rewriting_the_original(both):
    raw = original([CASES[0][0]], [CASES[5][0]])
    raw["conversation_history"] = deepcopy(raw["messages"])
    if not both:
        del raw["messages"]
    before = deepcopy(raw)
    result = replay.audit(raw, Serializer)
    assert raw == before
    assert result["hints"][0]["issue"] == "address_index"
    assert result["hints"][1]["next_query"] is None


@pytest.mark.parametrize("change", ["already", "reply", "name", "compaction", "returned", "arg", "disagree"])
def test_no_result_on_malformed_replay(change):
    raw = original([CASES[0][0]])
    if change == "already":
        raw["endpoint_feedback_mode"] = feedback.MODE
    elif change == "reply":
        raw["messages"][3]["content"] += " "
    elif change == "name":
        raw["messages"][3]["name"] = "other"
    elif change == "compaction":
        raw["num_compactions"] = 1
    elif change == "returned":
        raw["messages"][3]["tool_call_id"] = "other"
    elif change == "arg":
        raw["messages"][2]["tool_calls"][0]["function"]["arguments"] = "{}"
    else:
        raw["conversation_history"] = deepcopy(raw["messages"])
        raw["conversation_history"][3]["content"] = "{}"
    with pytest.raises((ValueError, KeyError)):
        replay.audit(raw, Serializer)


def test_projection_without_visible_problem_stays_unchanged():
    assert replay.audit(original([query(IP)]), Serializer) == {"messages": 1, "hints": []}


def test_refuse_inconsistent_history_even_when_serializer_echoes_same_content():
    raw = original([CASES[0][0]])
    raw["messages"][3].update(return_code=1)
    with pytest.raises(ValueError):
        replay.audit(raw, Serializer)


def test_no_new_metadata_on_error_message_with_existing_metadata():
    call = Serializer.model_validate(original([CASES[0][0]])["tool_calls"][0])
    msg = call.to_llm_message(extra_metadata={"reserved": True})
    meta, _ = metadata(msg)
    assert feedback.KEY not in meta


def test_reproduce_counts_shared_follow_up_only_once(monkeypatch):
    from pathlib import Path

    raw = original([CASES[0][0], CASES[2][0]], [query(IP)])
    monkeypatch.setattr(replay.upstream, "load", lambda _: SimpleNamespace(result_type=Serializer))
    monkeypatch.setattr(replay, "checks", lambda _: {})
    monkeypatch.setattr(replay.trajectory_cost, "FILES", ("FL01-r1.json",))
    monkeypatch.setattr(replay.trajectory_cost, "sources", lambda _: [Path("FL01-r1.json")])
    monkeypatch.setattr(replay.holmes_io, "read_response", lambda _: raw)
    result = replay.reproduce(Path("fixture"))
    summary = result["summary"]
    assert summary["hints"] == summary["with_later_query"] == 2
    assert summary["unchanged"] == summary["distinct_next_queries"] == 1
    assert summary["carried_bytes"] == 2 * summary["added_bytes"]
    assert PRIVATE not in json.dumps(result)


def test_failure_never_prints_payload(tmp_path, monkeypatch, capsys):
    def fail(_):
        raise ValueError(PRIVATE)

    monkeypatch.setattr(replay, "reproduce", fail)
    args = ["--source", str(tmp_path), "--out", str(tmp_path / "new.json")]
    with pytest.raises(SystemExit):
        replay.main(args)
    assert not (tmp_path / "new.json").exists()
    out = capsys.readouterr()
    assert PRIVATE not in out.err + out.out


def test_stored_manifest_is_exclusive(tmp_path, monkeypatch):
    path = tmp_path / "proof.json"
    monkeypatch.setattr(replay, "reproduce", lambda _: {"summary": {"runs": 0}})
    args = ["--source", str(tmp_path), "--out", str(path)]
    assert replay.main(args) == 0
    monkeypatch.setattr(replay, "reproduce", lambda _: pytest.fail("existing evidence"))
    with pytest.raises(SystemExit):
        replay.main(args)
    assert json.loads(path.read_bytes()) == {"summary": {"runs": 0}}
