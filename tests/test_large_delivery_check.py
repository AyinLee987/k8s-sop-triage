"""One-tool synthetic streams; no on-disk logs, agents or external commands."""

import json

import pytest

from scripts.large_delivery_check import measure

MARKS = ["ac" * 12, "12" * 12, "d7" * 12]
BODY = "甲" + MARKS[0] + "\n" + MARKS[1] + "\n" + MARKS[2] + "尾"


def _inspect(text=BODY, **changes):
    fields = {
        "type": "mcp_tool_call",
        "server": "oncall",
        "tool": "inspect",
        "status": "completed",
        "result": {"content": [{"type": "text", "text": text}]},
        "error": None,
    }
    return {"type": "item.completed", "item": fields | changes}


def _exec(start, uid="x", **changes):
    return {
        "type": "item.started" if start else "item.completed",
        "item": {
            "type": "tool_call",
            "id": uid,
            "tool": "exec",
            "namespace": "functions",
            "arguments": {"code": BODY},
            **changes,
        },
    }


def _stream(*events):
    return b"\n".join(json.dumps(e, ensure_ascii=False).encode() for e in events)


def test_full_body_no_overlap_and_no_unrelated_public_or_private_contents():
    raw = _stream(
        _exec(True, "before"),
        _exec(False, "before", result=BODY),
        _exec(True, output=BODY),
        _inspect(),
        _exec(False, output=[{"type": "text", "text": MARKS[1]}], private=BODY),
        _exec(True, "after"),
        _exec(False, "after", result=BODY),
        {
            "type": "item.completed",
            "item": {"type": "agent_message", "phase": "final_answer", "text": BODY},
        },
    )
    assert measure(raw, BODY, MARKS) == {
        "received_bytes": len(BODY.encode()),
        "same": 1,
        "prefix_bytes": len(BODY.encode()),
        "suffix_bytes": 0,
        "mcp_marks": "111",
        "exec_marks": "010",
    }


def test_trimmed_megabyte_page_and_separate_exec_result():
    source = MARKS[0] + " 头\n" + ("合成行\n" * 140000) + MARKS[1] + "\n尾 " + MARKS[2]
    actual = MARKS[0] + " 头\n" + "[clipped]" + "\n尾 " + MARKS[2]
    raw = _stream(
        _exec(True),
        _inspect(actual),
        _exec(False, result={"content": [{"type": "text", "text": MARKS[1]}]}),
    )
    result = measure(raw, source, MARKS)
    assert result["received_bytes"] == len(actual.encode())
    assert result["prefix_bytes"] == len((MARKS[0] + " 头\n").encode())
    assert result["suffix_bytes"] == len(("\n尾 " + MARKS[2]).encode())
    assert (result["same"], result["mcp_marks"], result["exec_marks"]) == (
        0,
        "101",
        "010",
    )
    assert not any(m in str(result) for m in MARKS)


def test_scan_entire_mcp_event_not_program_or_other_items():
    event = _inspect(MARKS[2])
    event["public_marker"] = MARKS[0]
    raw = _stream(
        _exec(True),
        {"type": "item.completed", "item": {"type": "reasoning", "text": BODY}},
        event,
        _exec(
            False,
            output="",
            result={
                "arguments": BODY,
                "private": BODY,
                "content": [{"type": "reasoning", "text": BODY}],
            },
        ),
    )
    result = measure(raw, BODY, MARKS)
    assert result["mcp_marks"] == "101" and result["exec_marks"] == "000"


@pytest.mark.parametrize(
    ("source", "got", "left", "right"),
    [
        ("abcabc", "abc", 3, 0),
        ("a", "aa", 1, 0),
        ("abc", "", 0, 0),
        ("", "", 0, 0),
        ("ababa", "abaaba", 3, 2),
        ("A甲尾", "A由尾", 3, 3),
        ("a\r\n", "a\n", 1, 1),
    ],
)
def test_byte_edges_never_overlap(source, got, left, right):
    result = measure(_stream(_inspect(got)), source, MARKS)
    assert (result["prefix_bytes"], result["suffix_bytes"]) == (left, right)
    assert left + right <= min(len(source.encode()), len(got.encode()))
    assert result["same"] == int(source == got)


@pytest.mark.parametrize(
    "raw",
    [
        _stream(_inspect()),
        _stream(_exec(True), _inspect(), _exec(False)),
        _stream(_exec(True), _inspect(), _exec(False, result={"unsupported": BODY})),
        _stream(_exec(True), _inspect(), _exec(False, "other", result=BODY)),
        _stream(
            _exec(True), _exec(True, "other"), _inspect(), _exec(False, output=BODY)
        ),
    ],
)
def test_unknown_exec_is_not_evidence_of_absence(raw):
    assert measure(raw, BODY, MARKS)["exec_marks"] == "???"


@pytest.mark.parametrize(
    "raw",
    [
        b"",
        b"not-json",
        _stream(_inspect(), _inspect()),
        _stream(_inspect(tool="handoff")),
        _stream(_inspect(server="other")),
        _stream(_inspect(status="failed")),
        _stream(_inspect(error={"message": BODY})),
        _stream(
            _inspect(
                result={"content": [{"type": "text", "text": BODY}], "isError": True}
            )
        ),
        _stream(
            _inspect(
                result={"content": [{"type": "text", "text": BODY}], "is_error": True}
            )
        ),
        _stream(_inspect(result=None)),
        _stream(_inspect(result={"content": []})),
        _stream(_inspect(result={"content": [{"type": "text", "text": BODY}] * 2})),
        _stream(_inspect(result={"content": [{"type": "image", "text": BODY}]})),
    ],
)
def test_reject_bad_completion_without_echo(raw):
    with pytest.raises(ValueError) as exc:
        measure(raw, BODY, MARKS)
    assert not any(m in str(exc.value) for m in MARKS)


@pytest.mark.parametrize(
    "marks",
    [
        [],
        MARKS[:2],
        MARKS[:2] + [MARKS[0]],
        MARKS[:2] + ["z" * 24],
        MARKS[:2] + ["c" * 23],
    ],
)
def test_marker_integrity(marks):
    with pytest.raises(ValueError):
        measure(_stream(_inspect()), BODY, marks)
