"""First-review decisions are made before the original outcome, author and future replies are known."""

import json
from copy import deepcopy
from hashlib import sha256

import pytest
from test_decision_qualification import _pending
from test_decision_scope import _scenario
from test_diagnosis_draft import answer, broken, example

from scripts import decision_coverage as lab


@pytest.mark.parametrize("kind", ["caller_ports", "table_fields", "address_field", "quote_jq", "quote_log"])
@pytest.mark.parametrize("sibling", [0, 1])
def test_tool_signals_are_nested_and_never_an_answer(monkeypatch, kind, sibling):
    row = {"state": "candidate", "kind": kind, "sibling_notices": sibling}
    monkeypatch.setattr(
        lab.decision_review, "review", lambda _: {"state": "tools", "turn": 1, "candidate": row}
    )
    monkeypatch.setattr(
        lab.decision_previews.decision_format, "inspect", lambda _: pytest.fail("looked at an answer")
    )
    state, turn, flags = lab._signals([], None)
    assert (state, turn) == ("tools", 1)
    assert (
        flags["isolated_fields"] is flags["fields_or_answer"] is (not kind.startswith("quote") and not sibling)
    )
    assert not flags["answer_preview"]
    assert all(flags[key] for key in ("tool_preview", "any_preview", "observer", "observer_or_preview"))


@pytest.mark.parametrize(
    "key", ["notices", "reply_issues", "cart_claim", "cart_gap", "quote_check", "symptom_check"]
)
def test_notices_are_not_previews(monkeypatch, key):
    note = {"state": "tools", "turn": 1, "candidate": {"state": "held"}, key: [1]}
    monkeypatch.setattr(lab.decision_review, "review", lambda _: note)
    _, _, flags = lab._signals([], None)
    assert flags["observer"] and flags["observer_or_preview"] and flags["including_structure"]
    assert not flags["tool_preview"] and not flags["any_preview"]


@pytest.mark.parametrize("mode", ["valid", "broken", "multiple", "text"])
def test_actual_format_check_has_separate_structural_and_preview_signals(mode):
    original = answer(json.dumps(example(), ensure_ascii=False))
    content = {"valid": original, "broken": answer(broken()), "multiple": original * 2, "text": "private"}[mode]
    messages = [{"role": "assistant", "token_count": 5, "content": content}]
    before = deepcopy(messages)
    state, turn, flags = lab._signals(messages, "private")
    assert (state, turn) == ("answer", 1) and before == messages
    assert flags["answer_preview"] is flags["any_preview"] is (mode == "broken")
    assert flags["including_structure"] is (mode != "valid")
    assert "private" not in repr(flags) and not flags["observer"]


@pytest.mark.parametrize("card", [True, False])
@pytest.mark.parametrize("matching", [True, False])
def test_scope_reminder_needs_matching_original_question_for_preview(card, matching):
    history, report = _scenario(card)
    question = history[0]["content"] if matching else "private"
    _, _, flags = lab._signals(history + [_pending(report, True)], question)
    assert flags["observer"] and flags["answer_preview"] is matching


def _screen(first=2, count=2):
    return {
        "first": dict.fromkeys(lab._PROFILES, first),
        "alerts": dict.fromkeys(lab._PROFILES, count),
        "turns": 3,
        "total_tokens": 12,
    }


def _cohort():
    keys = ["FL01-r" + str(n) + ".json" for n in range(1, 4)]
    screens = dict(zip(keys, [_screen(), _screen(3, 1), _screen(None, 0)], strict=True))
    labels = {name: {"passed": i > 0} for i, name in enumerate(keys)}
    return screens, labels


def test_first_hit_budget_and_exact_equal_count_control():
    screens, labels = _cohort()
    result = lab.summarize(screens, labels)
    assert result["failed"] == 1 and result["turns"] == 9
    assert "FL01" not in repr(result) + lab.render(result)
    for row in result["profiles"].values():
        assert (row["alerts"], row["runs"], row["first_at_tools"], row["first_at_answer"]) == (3, 2, 1, 1)
        assert (row["failed"], row["passed"]) == (1, 1)
        assert row["matched"] == {"plans": 3, "by_failures": {"0": 1, "1": 2}, "at_least": 2}


@pytest.mark.parametrize("n", [0, 1, 2, 3])
def test_each_question_keeps_its_own_notification_count(n):
    screens, labels = _cohort()
    for i in range(1, 4):
        key = f"FL02-r{i}.json"
        labels[key] = {"passed": False}
        screens[key] = _screen() if i <= n else _screen(None, 0)
    for row in lab.summarize(screens, labels)["profiles"].values():
        factor = 1 if n in (0, 3) else 3
        assert row["matched"]["plans"] == 3 * factor
        assert row["matched"]["by_failures"] == {str(n): factor, str(n + 1): 2 * factor}
        assert row["matched"]["at_least"] == 2 * factor


@pytest.mark.parametrize("damage", ["type", "missing", "short", "first", "alerts", "none", "excess", "turns"])
def test_invalid_joint_counts_are_rejected(damage):
    screens, labels = _cohort()
    key = "FL01-r1.json"
    row = screens[key]
    if damage == "type":
        labels[key]["passed"] = 1
    if damage == "missing":
        del labels[key]
    if damage == "short":
        del labels[key], screens[key]
    if damage in ("first", "alerts"):
        row[damage]["observer"] = True
    if damage == "none":
        row["first"]["observer"] = None
    if damage == "excess":
        row["alerts"]["observer"] = 3
    if damage == "turns":
        row["turns"] = 0
    with pytest.raises(ValueError):
        lab.summarize(screens, labels)


def test_freeze_all_prefixes_and_costs_before_grades(monkeypatch, tmp_path):
    screens, labels = _cohort()
    names = tuple(screens)
    monkeypatch.setattr(lab.trajectory_cost, "DEFAULT", tmp_path)
    monkeypatch.setattr(lab.trajectory_cost, "FILES", names)
    seen = []

    def signal(prefix, prompt):
        step = len(prefix)
        assert [r["content"] for r in prefix] == list(range(step))
        seen.append((prompt, step))
        return ("answer" if step == 3 else "tools"), step, dict.fromkeys(lab._PROFILES, step >= int(prompt))

    def checked(frozen, digests, *, verify_snapshot):
        assert verify_snapshot and frozen == screens
        assert seen == [(prompt, turn) for prompt in ("2", "3", "4") for turn in (1, 2, 3)]
        assert digests == {n: sha256((tmp_path / n).read_bytes()).hexdigest() for n in names}
        return labels, {}

    for i, name in enumerate(names, 2):
        payload = {"prompt": str(i), "messages": [{"role": "assistant", "content": j} for j in range(3)]}
        (tmp_path / name).write_text(json.dumps(payload), encoding="utf8")
    monkeypatch.setattr(lab, "_signals", signal)
    monkeypatch.setattr(lab.trajectory_cost, "audit", lambda _: ({"total_tokens": 12}, None))
    monkeypatch.setattr(lab.review_queue_audit, "checked_grades", checked)
    assert lab.collect()["runs"] == 3


def test_failure_has_no_identifiers_or_partial_output(monkeypatch, capsys):
    def fail():
        raise OSError("private-identifier")

    monkeypatch.setattr(lab, "collect", fail)
    with pytest.raises(SystemExit) as result:
        lab.main(["--json"])
    captured = capsys.readouterr()
    assert result.value.code == 2 and not captured.out and "private" not in captured.err
