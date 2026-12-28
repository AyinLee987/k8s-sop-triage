"""Test independent decoder boundaries. Synthetic oncall replies, no external requests."""

import pytest

from scripts.delivery_audit import INSPECT, compare, completed, project

K = b"test" * 8
ARGS = {"command": "logs internal-name"}
RAW = "one\nhidden\nthree"


def blocks(*parts):
    return {"content": [{"type": "text", "text": x} for x in parts]}


def mcp(args, result, status="completed", error=None):
    return completed(
        K,
        {
            "type": "item.completed",
            "item": {
                "type": "mcp_tool_call",
                "server": "oncall",
                "tool": "inspect",
                "status": status,
                "arguments": args,
                "result": result,
                "error": error,
            },
        },
    )


def bridge(data, **opts):
    # Mirror the local runner's line selection. The projection never sees omitted text.
    lines = data.splitlines()
    if opts.get("include"):
        lines = [s for s in lines if opts["include"] in s]
    lines = lines[opts.get("skip", 0) :]
    if "take" in opts:
        lines = lines[: max(0, opts["take"])]
    return project(K, INSPECT, ARGS | opts, blocks("\n".join(lines) or "(no rows)"))


def test_selection_changes_output_while_raw_command_and_response_stay_equal():
    a = bridge(RAW, include="hidden")
    b = bridge(RAW, skip=2, take=1)
    assert a == mcp(ARGS | {"include": "hidden"}, blocks("hidden"))
    assert b == mcp(ARGS | {"skip": 2, "take": 1}, blocks("three"))
    diff = compare([a], [b])
    assert (
        diff["operation"]
        and not diff["arguments"]
        and not diff["payload"]
        and not diff["match"]
    )
    assert "hidden" not in repr(a) and "internal-name" not in repr(b)


def test_unseen_suffix_and_distinct_filters_with_identical_text():
    a = bridge(RAW, take=1)
    b = bridge("one\nsecret", take=1)
    assert compare([a], [b])["match"]
    result = compare([a], [bridge(RAW, include="one")])
    assert result["payload"] and not result["match"]
    assert not compare([bridge(RAW)], [bridge(RAW, include="")])["match"]


def test_coupled_records_detect_swapped_replies_that_all_marginals_miss():
    a, b = bridge(RAW, take=1), bridge(RAW, skip=2)
    wrong = [
        mcp(ARGS | {"take": 1}, blocks("three")),
        mcp(ARGS | {"skip": 2}, blocks("one")),
    ]
    report = compare([a, b], wrong)
    assert all(report[k] for k in ("operation", "arguments", "payload"))
    assert not report["match"] and report["left"] == report["right"] == 2
    reverse = compare([a, b], [b, a])
    assert reverse["match"] and not reverse["same_order"]
    assert compare([a, a], [a, a])["repeated"]
    assert not compare([a, b, a], [a, b, b])["match"]
    assert not compare([a, b], [a])["match"]
    assert not compare([], [])["match"]


def test_boundaries_across_blocks_newlines_empty_and_error():
    for parts in [("a", "b"), ("ab\n",), ("a",), ("",)]:
        assert not compare([mcp(ARGS, blocks("ab"))], [mcp(ARGS, blocks(*parts))])[
            "match"
        ]
    assert mcp(ARGS, blocks("")) != bridge("", take=0)
    assert bridge(RAW, include="absent") == mcp(
        ARGS | {"include": "absent"}, blocks("(no rows)")
    )
    mark = mcp(ARGS, blocks("secret"), error={"message": "sensitive"})
    assert (
        mark.state == "error"
        and "secret" not in repr(mark)
        and "sensitive" not in repr(mark)
    )
    assert not compare([mark], [mark])["match"]
    assert mcp(ARGS, blocks("") | {"isError": True}).state == "error"


@pytest.mark.parametrize(
    "result",
    [
        None,
        {},
        blocks(),
        {"content": [{"type": "image", "data": "secret"}]},
        blocks("a") | {"structured_content": {"hidden": "secret"}},
        blocks("a") | {"unknown": True},
    ],
)
def test_unsupported_never_compares_equal(result):
    mark = mcp(ARGS, result)
    assert mark.state == "unsupported" and "secret" not in repr(mark)
    assert not compare([mark], [mark])["match"]


def test_key_scope_and_record_type():
    one = mcp(ARGS, blocks("one"))
    other = project(b"B" * 32, INSPECT, ARGS, blocks("one"))
    assert not compare([one], [other])["match"]
    assert not compare([one, other], [one, other])["match"]
    assert mcp(ARGS | {"skip": True}, blocks("one")).state == "unsupported"
    with pytest.raises(ValueError):
        completed(K, {"type": "item.started"})
    with pytest.raises(ValueError):
        project(b"short", INSPECT, ARGS, blocks("one"))
