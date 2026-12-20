"""The verified limiter can copy a stream. Unrelated equivalent histories cannot enter it."""

from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from test_cart_read_pair import _closed, _first, _history, _invoke

from triage.cart_read_pair import Followup


def copied(messages, flag=False):
    return SimpleNamespace(messages=deepcopy(messages), conversation_history_compacted=flag)


@pytest.mark.parametrize("duplicate", [False, True])
def test_only_direct_results_advance_and_the_original_limiter_owns_each_list(duplicate):
    originals, created = [], []

    def run(*, messages, extra):
        assert extra == 9
        originals.append(messages)
        for row in messages:
            row["token_count"] = 17
        result = copied(messages)
        if not duplicate:
            result.messages = messages
        created.append(result)
        return result

    with Followup() as owner:
        limit = owner.wrap_limiter(run)
        with pytest.raises(ValueError):
            owner.wrap_limiter(run)
        first = limit(messages=_history(), extra=9)
        _first(owner, first.messages)
        second = limit(messages=first.messages, extra=9)
        b = _invoke(owner, second.messages, 2)
        last = limit(messages=second.messages, extra=9)
        assert all(x is y for x, y in zip(created, (first, second, last), strict=True))
        assert len(originals) == 3
        assert len(originals[0]) == (1 if duplicate else 5)
        assert len(first.messages) == (3 if duplicate else 5)
        before = deepcopy(last.messages)
        annotated = owner.input(last.messages, b.call, b.receipt, compacted=False)
        assert "新增核实 1 行" in annotated[-1]["content"]
        assert "token_count" not in annotated[-1] and last.messages == before
        _closed(owner)
        assert limit(messages=last.messages, extra=9) is created[3]
        _closed(owner)


@pytest.mark.parametrize("turn", [1, 2])
@pytest.mark.parametrize(
    "problem",
    [
        "compressed",
        "unknown",
        "numeric",
        "wrong_source",
        "replacement",
        "count",
        "cache_bool",
        "mutated",
        "both_changed",
        "repeated",
        "closing",
        "raised",
        "missing",
    ],
)
def test_failed_transfers_leave_the_host_untouched_and_cannot_be_revived(turn, problem):
    def run(*, messages):
        if problem == "raised":
            raise LookupError("original")
        if problem == "missing":
            return None
        if problem == "closing":
            # A close during the host operation must not wait for the limiter to finish.
            with ThreadPoolExecutor(max_workers=1) as pool:
                pool.submit(owner.close).result(timeout=2)
        if problem == "both_changed":
            messages[0]["content"] += "!"
        if problem == "cache_bool":
            messages[-1]["token_count"] = True
        flag = {"compressed": True, "numeric": 0, "unknown": None}.get(problem, False)
        reply = copied(messages, flag)
        if problem == "mutated":
            reply.messages[0]["content"] += "!"
        if problem == "count":
            reply.messages[-1]["token_count"] = 27
        return reply

    with Followup() as owner:
        fn = Mock(side_effect=run)
        limit = owner.wrap_limiter(fn)
        history = _history()
        _first(owner, history)
        if turn == 2:
            b = _invoke(owner, history, 2)
        if problem == "wrong_source":
            history = deepcopy(history)
        if problem == "raised":
            with pytest.raises(LookupError, match="original"):
                limit(messages=history)
        else:
            result = limit(messages=history)
            if problem == "repeated":
                limit(messages=result.messages)
            if problem == "replacement":
                other = deepcopy(result.messages)
                if turn == 1:
                    _invoke(owner, other, 2)
                else:
                    assert owner.input(other, b.call, b.receipt, compacted=False) is other
        _closed(owner)
        assert fn.call_count == 1 + int(problem == "repeated")
