"""The same tool bytes can hide different sources or different out-of-window records."""

from copy import deepcopy
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from test_log_window_batch import _fixture

from triage import drift_prompt


def copy_result(*, messages):
    return SimpleNamespace(messages=deepcopy(messages), conversation_history_compacted=False)


@pytest.mark.parametrize("sources", [False, True])
@pytest.mark.parametrize("swap", ["different", "shallow", "draft", "message", "none"])
@pytest.mark.parametrize("transfer", ["direct", "before", "after"])
def test_receipts_cannot_follow_another_equal_transcript(sources, swap, transfer):
    batch, history, *_ = _fixture(empty=True, sources=sources)
    if transfer == "before":
        history = batch.limit(copy_result, messages=history).messages
    if swap == "different":
        _, other, *_ = _fixture(empty=True, sources=sources)
        assert history == other
        history = other
    if swap == "shallow":
        history = history.copy()
    if swap == "draft":
        history[1] = deepcopy(history[1])
    if swap == "message":
        history[-1] = deepcopy(history[-1])
    if transfer == "after":
        history = batch.limit(copy_result, messages=history).messages
    existing = deepcopy(history)
    out = batch.input(history, compacted=False, existing=existing)
    if swap == "none":
        mark = drift_prompt._READER_GUIDE if sources else drift_prompt._WINDOW_GUIDE
        assert all(mark in row["content"] for row in out[-2:])
        assert (drift_prompt._READER_GUIDE in out[-1]["content"]) == sources
        assert existing == history
    else:
        assert out is existing
    assert batch._host is None and not batch._notes


@pytest.mark.parametrize("case", ["repeat", "error", "close", "change", "missing", "flag", "token", "source"])
def test_failed_or_reentered_limit_never_retries_or_restores_receipts(case):
    batch, h, *_ = _fixture(empty=True, sources=True)

    def run(*, messages):
        if case == "error":
            raise LookupError("exception preserved")
        if case == "close":
            assert batch.input(h, compacted=False) is h
        if case == "missing":
            return None
        if case == "change":
            messages[0]["content"] += "!"
        if case == "token":
            messages[0]["token_count"] = False
        result = copy_result(messages=messages)
        if case == "flag":
            result.conversation_history_compacted = 0
        if case == "source":
            messages[0]["content"] += "!"
        return result

    fn = Mock(side_effect=run)
    if case == "error":
        with pytest.raises(LookupError, match="exception preserved"):
            batch.limit(fn, messages=h)
    else:
        result = batch.limit(fn, messages=h)
        if result is not None:
            h = result.messages
        if case == "repeat":
            h = batch.limit(fn, messages=h).messages
    assert batch.input(h, compacted=False) is h
    assert fn.call_count == 1 + int(case == "repeat")
    assert batch._host is None
