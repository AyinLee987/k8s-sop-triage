"""End-to-end controls for checking a missing event row without attributing model intent."""

import json

import pytest

from scripts import row_delivery_capture as capture
from scripts import row_delivery_run as run


def fixture(arm="all"):
    args, indices = run.arguments(0, arm)
    tags = [f"{i:016x}" for i in range(run.SIZE)]
    src = run.source([["other", 200, 7]] * run.SIZE, 0, tags)
    lines = src["lines"]
    body = run.reader.reply(src, [], args)[1]
    receipt = {"arguments": args, "text": body, "ok": True, "issued": 1}
    result = {"content": [{"type": "text", "text": body}], "isError": False}
    call = {
        "type": "item.completed",
        "item": {
            "type": "mcp_tool_call",
            "arguments": args,
            "server": "oncall",
            "tool": "inspect",
            "status": "completed",
            "result": result,
            "error": None,
        },
    }
    final = {"rows": [lines[n - 1] for n in indices]}
    events = [
        {"mcp": call},
        {"final": json.dumps(final)},
        {"end": True, "usage": {"input_tokens": 12, "output_tokens": 3}},
    ]
    return src, tags, indices, args, [receipt], events


@pytest.mark.parametrize(
    "arm,count,bits",
    [("all", 1536, "111"), ("slice", 128, "1"), ("filtered", 3, "111")],
)
def test_exact_text(arm, count, bits):
    result = run.measure(*fixture(arm))
    assert result["event"] == result["exact"] == bits
    assert result["same"] == 1 and result["sent"] == count


def test_truncated_event_is_not_evidence_of_inaccessibility():
    args = fixture()
    result = args[-1][0]["mcp"]["item"]["result"]
    result["content"][0]["text"] = "...".join(args[0]["lines"][::1535])
    record = run.measure(*args)
    assert not record["same"] and record["event"] == "101" and record["exact"] == "111"
    result["structuredContent"] = {"recoverable": args[1][767]}
    record = run.measure(*args)
    assert record["event"] == "111" and record["invalid_blocks"] > 0


@pytest.mark.parametrize("change", ["skip", "fields", "tamper"])
def test_row_recall_requires_every_field(change):
    args = fixture()
    events = args[-1]
    final = json.loads(events[1]["final"])
    lines = final["rows"]
    if change == "skip":
        del lines[1]
    if change == "fields":
        lines[1] = lines[1].replace("status=200", "status=400")
    if change == "tamper":
        lines[1] = lines[1].replace(args[1][767], "d" * 16)
    events[1]["final"] = json.dumps(final)
    assert run.measure(*args)["exact"] == "101"


@pytest.mark.parametrize(
    "change", ["repeat", "other", "changed", "duplicate", "two", "swap"]
)
def test_inadmissible_results(change):
    args = fixture()
    events = args[-1]
    if change == "repeat":
        events.insert(0, events[0])
    if change == "other":
        events.append({"bad": "other"})
    if change == "changed":
        args[-2][0]["text"] += "x"
    if change == "two":
        args[-2].append(args[-2][0])
    if change in ("duplicate", "swap"):
        result = json.loads(events[1]["final"])
        rows = result["rows"]
        if change == "duplicate":
            rows.append(rows[0])
        else:
            rows.reverse()
        events[1]["final"] = json.dumps(result)
    with pytest.raises(ValueError):
        run.measure(*args)


def test_minimize_recorded_events():
    hidden = ["reasoning", "todo_list", "tool_call"]
    raw = "\n".join(
        json.dumps(
            {"type": "item.completed", "item": {"type": k, "text": "do not store"}}
        )
        for k in hidden
    )
    assert run.public(raw) == []


@pytest.mark.parametrize(
    "path,expected",
    [
        ("/cart/checkout", "checkout"),
        ("/product/xyz", "product"),
        ("/login", "other"),
        ("/", "home"),
        ("/cart", "cart"),
    ],
)
def test_redacted_route_class(path, expected):
    assert (
        capture.classify("POST" if expected == "checkout" else "GET", path) == expected
    )


def test_two_endpoint_check_and_private_fields():
    from test_dispatch_note_capture import BASE, line

    cut = capture.cap.timestamp_ns(BASE + "16:00Z")
    entry = line("01:00", "private-id", "/product/secret")
    source = [line("00:59"), entry, entry, line("15:59", "second"), line("16:00")]
    rows, stats, _ = capture.read("\n".join(source), "frontend-demo", cut)
    assert rows == [["product", 200, 180], ["checkout", 200, 180]]
    assert stats == {"lines": 3, "completed": 2, "duplicate": 1}
    for malformed in (
        source[1:],
        source[:-1],
        source + [line("03:00", "private-id", status=401)],
    ):
        with pytest.raises(ValueError):
            capture.read("\n".join(malformed), "frontend-demo", cut)


def test_bound_and_anonymity():
    from test_dispatch_note_capture import BASE, line

    cut = capture.cap.timestamp_ns(BASE + "16:00Z")
    requests = [line("01:01", str(k), ms=k) for k in range(1540)]
    source = [line("00:59"), *requests, line("16:00")]
    rows, stats, _ = capture.read("\n".join(source), "frontend-demo", cut)
    assert stats["completed"] == 1540
    assert len(rows) == 1536 and rows[0][-1] == 4 and rows[-1][-1] == 1539
