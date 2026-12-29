import pytest

from scripts import history_rollout as trace


def call(key):
    return {"id": key, "function": {"name": "test"}}


def answer(*keys):
    return {
        "role": "assistant",
        "content": "" if keys else "done",
        "tool_calls": list(map(call, keys)),
    }


def reply(key):
    return {"role": "tool", "tool_call_id": key, "content": "response " + key}


def test_reverse_order_replies_remain_in_same_batch():
    events, speech, n = trace.visible(
        [answer("one", "two"), reply("two"), reply("one"), answer()]
    )
    assert n == 2
    assert speech == [2]
    assert events == {1: (1, "test", "response one"), 2: (1, "test", "response two")}


@pytest.mark.parametrize(
    "messages",
    [
        [answer("x"), answer()],
        [answer("x"), reply("y"), answer()],
        [answer("x"), reply("x"), answer("x"), reply("x"), answer()],
        [answer("x", "x"), reply("x"), reply("x"), answer()],
        [reply("x"), answer()],
    ],
)
def test_orphaned_or_reused_calls_fail_closed(messages):
    with pytest.raises(ValueError):
        trace.visible(messages)


def test_differentiate_a_release_event_from_evidence_of_a_served_order():
    if not (trace.base.ROOT / "v4-pilot-cpu2/FV07-r3.json").is_file():
        pytest.skip("requires the original archive")
    a, b, c = trace.read()
    assert [r["steps"] for r in (a, b, c)] == [23, 20, 27]
    assert all(row["text"] == [1, row["steps"]] for row in (a, b, c))
    assert c["old_mentions"] == [6] and not c["exit_tokens"]
    assert c["event"] == [2, 6] and c["order_steps"] == [24, 25, 25]
    assert c["order_windows"] == [
        [4, 4.31, 0, False],
        [18, 2.38, 2, False],
        [20, 2.12, 6, False],
    ]
    assert c["first_email_after_stop"] == 669 and c["email_rows"] == 27
