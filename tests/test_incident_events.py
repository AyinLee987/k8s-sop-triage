"""Offline synthetic checks of CLI privacy, delivery and handoff boundaries."""

import hashlib
import json

import pytest

from scripts.incident_events import compact, verify

SECRET = "DO-NOT-SAVE"
TEXT = "测试回包\n" + SECRET * 1000 + "\n"
FINAL = {
    "type": "item.completed",
    "item": {"type": "agent_message", "phase": "final_answer", "text": "自查"},
}
FINISH = {
    "type": "turn.completed",
    "usage": {"input_tokens": 42, "cached_input_tokens": 8, "output_tokens": 7},
}


def _raw(*events):
    return b"\n".join(json.dumps(ev, ensure_ascii=False).encode() for ev in events)


def _event(start, item_type, **fields):
    return {
        "type": "item.started" if start else "item.completed",
        "item": {"type": item_type, **fields},
    }


def _wrapper(start, uid="wrapper"):
    return _event(
        start,
        "tool_call",
        id=uid,
        tool="exec",
        namespace="functions",
        arguments={"code": SECRET},
        output=SECRET,
    )


def _call(uid="a", *, query="logs frontend", handoff=False, ok=True, text=TEXT):
    tool = "handoff" if handoff else "inspect"
    args = (
        {"stage": "findings", "text": "本次可见的症状"}
        if handoff
        else {"command": query, "take": 1}
    )
    common = {"id": uid, "server": "oncall", "tool": tool, "arguments": args}
    start = _event(True, "mcp_tool_call", status="in_progress", **common)
    done = _event(
        False,
        "mcp_tool_call",
        status="completed",
        result={
            "content": [{"type": "text", "text": text}],
            "isError": not ok,
            "structured_content": None,
        },
        error=None,
        **common,
    )
    receipt = {
        "tool": tool,
        "arguments": args.copy(),
        "ok": ok,
        "sha256": hashlib.sha256(text.encode()).hexdigest(),
        "size": len(text.encode()),
    }
    return start, done, receipt


def _batch(*ev):
    return compact(_raw(_wrapper(True), *ev, _wrapper(False), FINAL, FINISH))


def test_keep_only_public_claims_checksums_and_token_counts():
    start, done, receipt = _call()
    log = compact(
        _raw(
            {"type": "thread.started", "thread_id": SECRET},
            {"type": "turn.started"},
            _event(False, "reasoning", text=SECRET),
            _event(False, "todo_list", text=SECRET),
            _event(False, "agent_message", phase="commentary", text=SECRET),
            _wrapper(True),
            start,
            done,
            _wrapper(False),
            FINAL,
            _event(False, "agent_message", phase=None, text="最终原句\n附自查"),
            _event(True, "agent_message", phase="final_answer", text=SECRET),
            _event(False, "agent_message", phase="commentary", text=SECRET),
            {"type": "turn.completed", "usage": FINISH["usage"] | {"details": SECRET}},
        )
    )
    assert log["issues"] == [] and SECRET not in json.dumps(log)
    assert log["usage"] == FINISH["usage"]
    assert log["final"] == "最终原句\n附自查"
    (call,) = log["calls"]
    assert call["batch"] == 1 and call["sha256"] == receipt["sha256"]
    assert call["arguments"] == receipt["arguments"]
    assert verify(log, [receipt]) == []
    assert verify(
        log, [receipt | {"sha256": hashlib.sha256(TEXT.strip().encode()).hexdigest()}]
    )


def test_direct_calls_get_their_own_batches_and_preserve_stage_text():
    a, b, r = _call()
    x, y, t = _call("h", handoff=True)
    log = compact(_raw(a, b, x, y, FINAL, FINISH))
    assert log["issues"] == [] and [c["batch"] for c in log["calls"]] == [1, 2]
    assert log["calls"][1]["arguments"] == t["arguments"]
    assert verify(log, [r, t]) == [] and verify(log, [t, r])
    assert "shared_handoff" in verify(_batch(a, b, x, y), [r, t])


def test_reordering_allowed_only_while_calls_actually_overlap():
    a, x, ra = _call()
    b, y, rb = _call("b", query="events")
    c, z, rc = _call("c", query="pods")
    # b overlaps both, but c starts after a is complete.
    log = _batch(a, b, x, c, z, y)
    assert not log["issues"] and [r["batch"] for r in log["calls"]] == [1, 1, 1]
    for perm in ([ra, rb, rc], [rb, ra, rc], [ra, rc, rb]):
        assert verify(log, perm) == []
    assert verify(log, [rb, rc, ra])
    assert verify(log, [ra, ra, rc])
    assert verify(log, [ra, rc])
    assert verify(log, [ra, rc, rb, rb])
    assert verify(_batch(a, x, b, y), [rb, ra])


def test_identical_concurrent_calls_match_earliest_completion_first():
    a, x, ra = _call()
    b, y, rb = _call("b")
    c, z, rc = _call("c", query="events")
    log = _batch(a, b, y, c, z, x)
    assert verify(log, [ra, rc, rb]) == []
    assert verify(log, [rc, ra, rb])
    assert verify(log, [ra, rb, rb])


def test_exec_boundaries_and_all_receipt_fields_are_checked():
    a, x, ra = _call()
    b, y, rb = _call("b", query="events")
    log = compact(
        _raw(
            _wrapper(True),
            a,
            x,
            _wrapper(False),
            _wrapper(True, "other"),
            b,
            y,
            _wrapper(False, "other"),
            FINAL,
            FINISH,
        )
    )
    assert verify(log, [ra, rb]) == [] and verify(log, [rb, ra])
    for change in (
        {"ok": False},
        {"ok": 1},
        {"tool": "handoff"},
        {"sha256": "a" * 64},
        {"arguments": {"take": True, "command": "logs frontend"}},
    ):
        assert verify(log, [ra | change, rb])


@pytest.mark.parametrize("marker", ["isError", "is_error", "failed", "transport"])
def test_errors_still_require_the_exact_error_response(marker):
    start, end, receipt = _call(ok=False)
    result = end["item"]["result"]
    result.pop("isError")
    if marker == "failed":
        end["item"]["status"] = "failed"
    elif marker == "transport":
        end["item"]["error"] = {"message": SECRET}
    else:
        result[marker] = True
    log = _batch(start, end)
    assert not log["issues"] and SECRET not in json.dumps(log)
    assert log["calls"][0]["ok"] is False
    assert not verify(log, [receipt]) and verify(log, [receipt | {"ok": True}])


@pytest.mark.parametrize(
    "bad_result",
    [
        None,
        {"content": []},
        {"content": [{"type": "image", "data": SECRET}]},
        {"content": [{"type": "text", "text": SECRET}] * 2},
        {
            "content": [{"type": "text", "text": "ok"}],
            "structuredContent": {"hidden": SECRET},
        },
    ],
)
def test_missing_or_ambiguous_response_is_not_an_empty_page(bad_result):
    start, end, receipt = _call()
    end["item"]["result"] = bad_result
    log = _batch(start, end)
    assert log["issues"] and not log["calls"] and verify(log, [receipt])
    assert SECRET not in json.dumps(log)


def test_reject_missing_reused_and_changed_call_events():
    start, end, _ = _call()
    other, other_end, _ = _call("b")
    for log in (
        _batch(start),
        _batch(end),
        _batch(start, start, end),
        _batch(start, end, start, end),
        _batch(start, other_end),
        compact(_raw(start, other, end, other_end, FINAL, FINISH)),
        compact(_raw(_wrapper(True), start, _wrapper(False), end, FINAL, FINISH)),
    ):
        assert log["issues"]
    end["item"]["arguments"] = {"command": "pods"}
    assert _batch(start, end)["issues"]


def test_reject_nonpublic_sources_malformed_lines_and_secrets_without_echo():
    for change in (
        {"server": SECRET},
        {"tool": SECRET},
        {"arguments": {"code": SECRET}},
        {"arguments": {"command": "Bearer " + SECRET * 3}},
    ):
        start, end, _ = _call()
        start["item"].update(change)
        end["item"].update(change)
        log = _batch(start, end)
        assert not log["calls"] and log["issues"] and SECRET not in json.dumps(log)
    log = compact(
        _raw(
            _event(False, "command_execution", stdout=SECRET),
            _event(
                False,
                "agent_message",
                phase="final_answer",
                text="kubeconfig=" + SECRET,
            ),
            {"type": "turn.failed", "error": {"message": SECRET}},
        )
        + b'\n{"type":"error","type":"error"}\n'
        + SECRET.encode()
    )
    assert log["issues"] and log["usage"] is None and log["final"] == ""
    assert SECRET not in json.dumps(log)


def test_only_last_final_counts_and_it_must_follow_the_last_call():
    a, b, _ = _call()
    legacy = _event(False, "agent_message", text="older")
    assert "premature_final" in compact(_raw(legacy, a, b, FINISH))["issues"]
    settled = compact(_raw(legacy, a, b, FINAL, FINISH))
    assert settled["final"] == "自查" and not settled["issues"]


@pytest.mark.parametrize("change", [{"start": 2}, {"end": 1}, {"batch": True}])
def test_tampered_public_boundaries(change):
    a, b, receipt = _call()
    log = _batch(a, b)
    log["calls"][0].update(change)
    assert verify(log, [receipt])
