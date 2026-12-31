import pytest

from scripts import relay_input as i


def test_mask_before_excerpt_and_consistency():
    book = {}
    one = i.clean(
        "x 10.1.2.3 app@internal.test http://[::1]:9090/\npassword=private\ncartservice abc123de-0000-2222-a222-456789abcdef",
        book,
    )
    assert "cartservice" in one
    assert all(x not in one for x in ("10.1.", "@", "http", "private", "abc123"))
    assert i.clean("10.1.2.3", book) in one
    assert i.shorten("a" * 800 + "gone" + "z" * 800) == ["a" * 800, "z" * 800]
    assert i.shorten("a" * 1600) == ["a" * 1600]
    with pytest.raises(ValueError):
        i.clean("ground_truth", book)


def test_only_complete_visible_replies_and_no_author_text(monkeypatch):
    def make(name, number, data):
        return {
            "tool_name": name,
            "tool_call_id": str(number),
            "result": {"params": {}, "data": data},
        }

    raw = {
        "tool_calls": [
            make("TodoWrite", 1, "task"),
            make("fetch_skill", 2, "skill"),
            make("fetch_pod_logs", 3, "early"),
            make("fetch_pod_logs", 4, "late"),
        ]
    }
    history = [
        {
            "role": "assistant",
            "content": "answer",
            "tool_calls": [{"id": x["tool_call_id"]} for x in raw["tool_calls"]],
        }
    ]
    history.extend({"role": "tool", "tool_call_id": str(n)} for n in (1, 2, 3, 4))
    rows = [
        {"turn": t, "issued": n, "outcome": "returned"}
        for n, t in enumerate([1, 2, 8, 9], 1)
    ]
    monkeypatch.setattr(i.source.source.seal, "messages", lambda x: history)
    monkeypatch.setattr(i.receipt, "audit", lambda *x: rows)
    monkeypatch.setattr(i, "ticket", lambda *x: {"q": "help"})
    intro, early, full, cut, stop = i.pages(raw)
    assert (cut, stop) == (8, 9)
    assert i.choices(early) == [3] and i.choices(full) == [3, 4]
    assert all(
        word not in i.h.encode([intro, early])
        for word in ("answer", "task", "skill", "late")
    )
    assert "early" in i.h.encode(early)


def test_slow_reply_must_not_cross_an_assistant_turn():
    pair = {"role": "assistant", "tool_calls": [{"id": "x"}, {"id": "y"}]}
    x, y = ({"role": "tool", "tool_call_id": k} for k in "xy")
    last = {"role": "assistant"}
    i.check_batches([pair, y, x, last])
    for messages in ([pair, y, last, x], [pair, x, x], [pair, y], [x, pair, y]):
        with pytest.raises(ValueError):
            i.check_batches(messages)


def test_evidence_filter():
    assert i.choices(
        [
            {"状态": "returned", "号": 1, "回包": ["found"]},
            {"状态": "empty", "号": 2, "回包": ["0"]},
            {"状态": "returned", "号": 3, "回包": [" "]},
        ]
    ) == [1]


def test_ticket_drops_original_instructions_and_answer():
    prompt = "用户反馈：异常\n监控看到的用户侧情况：变慢\n\n原文跟进要求"
    history = [
        {
            "role": "user",
            "content": prompt + "The current UTC timestamp in seconds is 100.",
        },
        {"role": "assistant", "content": "final"},
    ]
    assert i.ticket({"prompt": prompt}, history) == {
        "用户反馈": "异常",
        "监控": "变慢",
        "原始查询时钟UTC秒": 100,
    }
