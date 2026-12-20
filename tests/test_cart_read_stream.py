"""A second receipt may annotate only one temporary, still-verifiable input."""

from copy import deepcopy

import pytest
from test_cart_read_pair import _closed, _first, _history, _invoke

from triage import cart_read_pair as pair
from triage import drift_prompt


def _prepare(owner):
    history = _history()
    _first(owner, history)
    b = _invoke(owner, history, 2)
    history[-1]["token_count"] = 7
    return history, b


def test_only_one_input_and_no_backflow():
    with pair.Followup() as owner:
        h, b = _prepare(owner)
        expected = deepcopy(h)
        edited = owner.input(h, b.call, b.receipt, compacted=False)
        _closed(owner)
        assert edited is not h and h == expected
        assert edited[:-1] == h[:-1] and "token_count" not in edited[-1]
        assert edited[-1]["content"].startswith(h[-1]["content"] + "\n\n" + drift_prompt._CART_FOLLOWUP)
        assert "补页新增核实 1 行" in edited[-1]["content"]
        assert drift_prompt._clean(h) and not drift_prompt._clean(edited)
        assert owner.input(h, b.call, b.receipt, compacted=False) is h
        edited[0]["content"] += "!"
        assert h == expected

    with pair.Followup() as next_owner:
        c = _invoke(next_owner, edited, 3)
        assert next_owner.accept(edited, c.call, c.receipt, compacted=False) is None
        _closed(next_owner)


def test_byte_limit_is_inclusive():
    with pair.Followup() as owner:
        h, b = _prepare(owner)
        edited = owner.input(h, b.call, b.receipt, compacted=False)
        n = len(edited[-1]["content"].encode()) - len(h[-1]["content"].encode())
        assert 0 < n <= 1024
    for size in (n - 1, n, 0, True, n * 1.0, 1025):
        with pair.Followup() as owner:
            h, b = _prepare(owner)
            result = owner.input(h, b.call, b.receipt, compacted=False, max_added_bytes=size)
            assert (result is not h) == (size == n and type(size) is int)
            _closed(owner)


@pytest.mark.parametrize("fault", ["compacted", "copied", "changed", "existing", "no_ticket", "first"])
def test_never_attach_to_a_different_input(fault):
    with pair.Followup() as owner:
        if fault == "first":
            h = _history()
            b = _invoke(owner, h, 1)
        else:
            h, b = _prepare(owner)
        if fault == "copied":
            h = deepcopy(h)
        if fault == "changed":
            h[0]["content"] += "!"
        if fault == "existing":
            h[-1]["content"] += "\n\n" + drift_prompt._READER_GUIDE
        if fault == "no_ticket":
            b.receipt = None
        assert owner.input(h, b.call, b.receipt, compacted=fault == "compacted") is h
        _closed(owner)


def test_wording_identifies_both_reader_failures_and_unmatched_rows():
    info = {
        "first": {"issued": 9, "current": "failed", "previous": "read"},
        "second": {"issued": 10, "current": "read", "previous": "failed"},
        "targets": 12,
        "initial": 4,
        "gained": 5,
        "not_matched": 1,
        "not_shown": 2,
        "additional_shown": 7,
    }
    note = pair._notice(info)
    assert "首查 #9，补查 #10" in note
    assert "首查当前容器读取失败" in note and "补查前一容器读取失败" in note
    assert "缺少 1 行匹配" in note and "未展示 2 行" in note
    assert "另有 7 行超出首批份数" in note
    assert "不能据此" in note and "不保证日志完整" in note
    assert len(note.encode()) <= 1024


def test_context_limiter_must_be_verified_before_parsing():
    from scripts import cart_context_replay

    with pytest.raises(ValueError):
        cart_context_replay.bind(b"not a Python module!")
