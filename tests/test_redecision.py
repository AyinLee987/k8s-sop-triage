"""The two arms share a prefix but cannot borrow a nonmatching tool reply."""

from copy import deepcopy

import pytest

from scripts import redecision as runner
from triage import holmes_io, redecision, tool_coach

STOP = {"stop": True}


def _history():
    return [
        {"role": "system", "content": "hidden-system"},
        {"role": "user", "content": "question"},
        {
            "role": "assistant",
            "reasoning_content": "hidden-reason",
            "content": "hidden-draft",
            "tool_calls": [
                {"id": "a", "function": {"name": "test", "arguments": "bad"}}
            ],
        },
        {"role": "tool", "name": "test", "tool_call_id": "a", "content": "failed"},
        {
            "role": "assistant",
            "tool_calls": [
                {"id": "b", "function": {"name": "test", "arguments": '{"n": 1}'}}
            ],
        },
        {"role": "tool", "name": "test", "tool_call_id": "b", "content": "later"},
        {"role": "assistant", "content": "hidden-report"},
    ]


@pytest.fixture
def trial(tmp_path, monkeypatch):
    history = _history()
    calls = [{"tool_call_id": k} for k in ("b", "a")]

    def advise(prefix):
        assert prefix == history[:4]
        return [
            tool_coach.Advice(
                {"issued": 1, "code": "log_unquoted", "field": "filter"},
                {"private_draft": True},
            )
        ]

    monkeypatch.setattr(tool_coach, "advise", advise)
    cut, base, notes = redecision.freeze(history)
    assert cut == 4
    monkeypatch.setattr(
        runner, "cohort", lambda: {"FL02-r1": (base, notes, cut, history, calls)}
    )
    folder = tmp_path / "private"
    ticket = runner.prepare(folder)
    binding = ticket["binding"]
    _, plan = runner.load(folder, binding)
    return folder, binding, list(plan)


def test_only_review_changes_and_no_hidden_or_future_text(trial):
    folder, _, tickets = trial
    left, right = [runner._read(folder / t / "packet.json") for t in tickets]
    assert sorted([len(left.pop("review")), len(right.pop("review"))]) == [0, 1]
    assert (
        left
        == right
        == {
            "question": "question",
            "events": [
                {
                    "issued": 1,
                    "turn": 1,
                    "tool": "test",
                    "arguments": "bad",
                    "reply": "failed",
                }
            ],
        }
    )
    with pytest.raises(FileExistsError):
        runner.prepare(folder)


@pytest.mark.parametrize(
    "change", ["packet", "private", "binding", "ticket", "existing_answer"]
)
def test_no_delivery_if_the_assigned_material_changed(trial, change):
    folder, binding, (ticket, _) = trial
    sub = folder / ticket
    runner._write(sub / "decision.json", STOP)
    if change == "packet":
        (sub / "packet.json").write_text("{}", encoding="utf8")
    if change == "private":
        (folder / "private.json").write_text("{}", encoding="utf8")
    if change == "binding":
        binding = "0" * 64
    if change == "ticket":
        ticket = "../private"
    if change == "existing_answer":
        runner._write(sub / "answer.json", {})
    with pytest.raises(ValueError):
        runner.reveal(folder, binding, ticket)
    assert not (sub / "receipt.json").exists()


@pytest.mark.parametrize(
    "decision",
    [
        None,
        {"stop": 1},
        {"stop": True, "tool": "test"},
        {"tool": "test", "params": "bad"},
        {},
        {"params": {}},
    ],
)
def test_invalid_request_fails_closed(decision):
    with pytest.raises(ValueError):
        redecision.reveal(_history(), [], 4, decision)


@pytest.mark.parametrize("n", [False, True, "1", 1.0, 2, None])
def test_even_equal_python_values_cannot_unlock_a_response(n):
    decision = {"tool": "test", "params": {"n": n}}
    assert redecision.reveal(_history(), [], 4, decision) == {"status": "unavailable"}


def test_no_earlier_match_no_estimated_result():
    history = _history()
    decision = {"tool": "test", "params": {"n": 1}}
    assert redecision.reveal(history, [], 6, decision) == {"status": "unavailable"}
    assert redecision.reveal(history, [], 4, {**decision, "tool": "test2"}) == {
        "status": "unavailable"
    }
    with pytest.raises(ValueError):
        redecision.reveal(history, [], 4, decision)


def test_full_observation_has_no_report_reasoning_or_system_message():
    history = _history()
    packet = redecision.evidence(history[:-1])
    assert packet["question"] == "question"
    assert [e["reply"] for e in packet["events"]] == ["failed", "later"]
    assert "hidden" not in str(packet)
    for bad in (history, history[1:-1], history[:3], history[:3] + history[4:-1]):
        with pytest.raises(ValueError):
            redecision.evidence(bad)


@pytest.mark.parametrize(
    "corrupt", ["decision", "receipt", "bindings", "missing", "none"]
)
def test_each_receipt_is_bound_to_its_frozen_choice_for_grading(trial, corrupt):
    folder, binding, tickets = trial
    bindings = {}
    for ticket in tickets:
        sub = folder / ticket
        runner._write(sub / "decision.json", STOP)
        review = runner.reveal(folder, binding, ticket)
        assert review["status"] == "stopped"
        bindings[ticket] = review["binding"]
        with pytest.raises(FileExistsError):
            runner.reveal(folder, binding, ticket)
        runner._write(sub / "answer.json", {"root_causes": []})
    if corrupt == "none":
        (pair,) = runner.collect(folder, binding, bindings)
        assert pair["sid"] == "FL02" and pair["repeat"] == 1
        assert pair["plain"] == pair["coached"] == {"root_causes": []}
        return
    if corrupt == "bindings":
        bindings[tickets[0]] = "0" * 64
    elif corrupt == "missing":
        bindings.pop(tickets[0])
    else:
        (folder / tickets[0] / f"{corrupt}.json").write_text("{}", encoding="utf8")
    with pytest.raises(ValueError):
        runner.collect(folder, binding, bindings)


@pytest.mark.parametrize("batch", [None, []])
def test_intermediate_non_tool_turn_does_not_shift_the_cut(batch):
    history = _history()
    history.insert(4, {"role": "assistant", "content": "draft", "tool_calls": batch})
    with pytest.raises(ValueError):
        redecision.freeze(history)


def test_real_training_set_has_three_verifiable_one_step_suffixes():
    cases = runner.cohort()
    assert set(cases) == {"FL04-r3", "FL05-r1", "FL09-r2", "FL10-r2"}
    delivered = 0
    for base, notes, cut, history, archive in cases.values():
        original = deepcopy(history)
        assert len(notes) == 1
        assert not {"reasoning_content", "analysis", "tool_calls"} & base.keys()
        hidden = deepcopy(history)
        hidden[-1]["content"] = "never show this"
        assert redecision.freeze(hidden) == (cut, base, notes)
        if not history[cut].get("tool_calls"):
            assert redecision.reveal(
                history, archive, cut, {"tool": "test", "params": {}}
            ) == {"status": "unavailable"}
            continue
        fn = history[cut]["tool_calls"][0]["function"]
        exact = {"tool": fn["name"], "params": holmes_io.parse_object(fn["arguments"])}
        result = redecision.reveal(history, list(reversed(archive)), cut, exact)
        assert result == {"status": "delivered", "reply": history[cut + 1]["content"]}
        delivered += 1
        changed = deepcopy(history)
        changed[cut + 1]["content"] += "\nchanged"
        with pytest.raises(ValueError):
            redecision.reveal(changed, archive, cut, exact)
        assert history == original
        assert result["reply"] not in [item["reply"] for item in base["events"]]
    assert delivered == 3


def test_double_decision_key_is_rejected(tmp_path):
    path = tmp_path / "double.json"
    path.write_text('{"stop":true,"stop":true}', encoding="utf8")
    with pytest.raises(ValueError):
        runner._read(path)
