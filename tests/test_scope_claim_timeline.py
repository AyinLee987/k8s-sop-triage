"""Synthetic coverage of public words before and after a retractable warning."""

from copy import deepcopy

import pytest
from test_scope_decisions import _example

from scripts import scope_claim_timeline as audit


def _example_with_end():
    messages = _example()
    messages[4]["reasoning_content"] = "private"
    messages[1]["reasoning_content"] = "private"
    messages[6]["content"] = "   "
    messages[9]["content"] = "private note"
    return [*messages, {"role": "assistant", "content": "private answer"}]


def test_one_contemporaneous_observation_per_decision(monkeypatch):
    messages = _example_with_end()
    original = deepcopy(messages)
    calls = []
    read = audit.monitor_population.inspect

    def snapshot(prefix):
        calls.append(len(prefix))
        assert all("content" not in row for row in prefix if row["role"] == "assistant")
        return read(prefix)

    monkeypatch.setattr(audit.monitor_population, "inspect", snapshot)
    observed = audit.timeline(iter(messages))
    assert original == messages
    assert calls == [6, 9, 12]
    assert observed["first_batch"] == 2
    assert [r["minimum"] for r in observed["decisions"]] == [0, 0, 1, 0]
    assert [r["turn"] for r in observed["decisions"]] == [1, 2, 3, 4]
    assert [r["public"] for r in observed["decisions"]] == [False, False, True, True]
    assert [r["terminal"] for r in observed["decisions"]] == [False, False, False, True]
    assert "private" not in str(observed)


@pytest.mark.parametrize(
    "bad",
    ["incomplete", "after", "no_end", "blank", "nontext", "new_question", "duplicate"],
)
def test_unscorable_inputs_do_not_turn_into_negative_controls(bad):
    messages = _example_with_end()
    if bad == "incomplete":
        del messages[8]
    elif bad == "after":
        messages.append(messages[-1])
    elif bad == "no_end":
        messages.pop()
    elif bad == "blank":
        messages[-1]["content"] = "\n"
    elif bad == "nontext":
        messages[1]["content"] = [{"reasoning": "private"}]
    elif bad == "new_question":
        messages.insert(9, {"role": "user", "content": "private change"})
    else:
        messages[9]["tool_calls"][0]["id"] = messages[1]["tool_calls"][0]["id"]
    with pytest.raises(ValueError):
        audit.timeline(messages)


def test_mismatch_with_locked_prefix_fails(monkeypatch):
    def archive(args):
        assert args.run is None and not args.stdin
        yield "FL02-r1", _example_with_end()

    monkeypatch.setattr(audit.archive, "_inputs", archive)
    with pytest.raises(ValueError):
        dict(audit.collect())


def test_numeric_selection_is_duplicate_aware_and_ignores_unclaimed_rows():
    prefix = _example()[:9]
    assert audit.selected_bound(prefix, [("order_ok", 12)] * 4) == {
        "selected": 4,
        "minimum": 0,
    }
    assert audit.selected_bound(prefix, [("order_ok", 12)] * 5) == {
        "selected": 5,
        "minimum": 1,
    }
    with pytest.raises(ValueError):
        audit.selected_bound(prefix, [("order_ok", 12)] * 6)
    with pytest.raises(ValueError):
        audit.selected_bound(_example(), [("order_ok", 12)] * 5)
