import json

import pytest

from scripts import dispatch_note_capture as cap
from scripts import dispatch_note_run as run

BASE = "2026-01-01T00:"


def line(t, key="x", path="/cart/checkout", status=200, ms=180):
    return (
        BASE
        + t
        + "Z "
        + json.dumps(
            {
                "message": "request complete",
                "http.req.id": key,
                "http.req.path": path,
                "http.req.method": "POST" if path == "/cart/checkout" else "GET",
                "http.resp.status": status,
                "http.resp.took_ms": ms,
            }
        )
    )


def collect(lines):
    return cap.parse(
        "\n".join(lines), "frontend-demo", cap.timestamp_ns(BASE + "03:00Z")
    )


def test_frozen_boundaries_and_equal_reprints():
    first = line("01:00", status=400)
    records = [
        line("00:59"),
        first,
        first,
        line("02:00", "r", ms=179),
        line("02:59", "y", "/product/a", status=399),
        line("03:00", "z"),
    ]
    result, stats = collect(records)
    assert result == [
        ("checkout", "older", 1, 1, 1, 180),
        ("checkout", "recent", 1, 0, 0, 179),
        ("product", "older", 0, 0, 0, None),
        ("product", "recent", 1, 1, 0, 180),
    ]
    assert stats == {"duplicate": 1, "completed": 4, "lines": 4}


@pytest.mark.parametrize(
    "logs",
    [
        [line("01:00"), line("03:00")],
        [line("00:59"), line("02:59")],
        [line("00:59"), line("01:00"), line("02:01"), line("03:00")],
        [line("00:59"), line("01:00", ms=-1), line("03:00")],
        [line("00:59"), BASE + "01:01Z missing row", line("03:00")],
    ],
)
def test_unverifiable_slice(logs):
    with pytest.raises(ValueError):
        collect(logs)


def test_only_public_text_and_selected_events():
    kept = run.public(
        "\n".join(
            json.dumps(ev)
            for ev in [
                {
                    "type": "item.completed",
                    "item": {"type": "reasoning", "text": "private"},
                },
                {
                    "type": "item.completed",
                    "item": {
                        "type": "agent_message",
                        "id": "i",
                        "text": "ready",
                        "phase": "commentary",
                    },
                },
                {
                    "type": "item.started",
                    "item": {
                        "type": "tool_call",
                        "tool": "exec",
                        "id": "e",
                        "arguments": "hidden",
                    },
                },
            ]
        ).encode()
    )
    assert (
        len(kept) == 2
        and kept[0]["text"] == "ready"
        and set(kept[1]) == {"kind", "id", "type", "tool"}
    )


def test_same_question_regardless_of_arm():
    assert [v for _, v in run.ORDER] == [False, True, True, False]
    assert [t for t, _ in run.ORDER] == ["checkout", "checkout", "product", "product"]


def sample():
    ledger = []
    events = []
    for i, period in enumerate(("older", "recent")):
        args = {"period": period}
        if i:
            args["handoff"] = "前一段待核"
        d = {"kind": "tool_call", "tool": "exec", "id": f"a{i}"}
        m = {"kind": "mcp_tool_call", "id": f"m{i}", "args": args}
        events.extend(
            [
                {**d, "type": "item.started"},
                {**m, "type": "item.started", "status": "in_progress"},
                {
                    **m,
                    "type": "item.completed",
                    "status": "completed",
                    "body": [period],
                },
                {**d, "type": "item.completed"},
            ]
        )
        ledger.append({"ok": True, "arguments": args, "text": period})
    events.extend(
        [
            {
                "kind": "agent_message",
                "type": "item.completed",
                "id": "finish",
                "phase": "final_answer",
                "text": "done",
            },
            {"type": "turn.completed", "usage": {"input_tokens": 42}},
        ]
    )
    return events, ledger


def test_separate_dispatch_required_for_evidence():
    from scripts import dispatch_note_check as check

    events, ledger = sample()
    info, _ = check.check(events, ledger)
    assert info == (2, 0, 0, 0, 1, "older", "recent", 1)
    events[7]["id"] = "a0"
    del events[3:5]
    info, _ = check.check(events, ledger)
    assert info[-1] == 0


def test_damaged_evidence():
    from scripts import dispatch_note_check as check

    events, ledger = sample()
    events[2]["body"] = ["unmatched"]
    with pytest.raises(ValueError):
        check.check(events, ledger)
    events, ledger = sample()
    events[-2]["phase"] = None
    with pytest.raises(ValueError):
        check.check(events, ledger)


def test_published_data():
    import csv
    from pathlib import Path

    from scripts import dispatch_note_check as check

    base = Path(__file__).resolve().parents[1] / "docs"
    with (base / "DISPATCH_NOTE.csv").open(encoding="utf8", newline="") as f:
        reader = csv.DictReader(f)
        assert tuple(reader.fieldnames) == check.COLUMNS
        data = list(reader)
    assert [(v["task"], int(v["prompted"])) for v in data] == list(run.ORDER)
    assert all(
        v["calls"] == "2" and v["separate"] == "1" and v["after_first"] == "0"
        for v in data
    )
    assert [int(v["note"]) for v in data] == [0, 0, 1, 0]
    assert sum(int(v["tokens"]) for v in data) == 179184


def test_reversed_replies_within_one_batch_are_not_evidence():
    from scripts import dispatch_note_check as check

    events, ledger = sample()
    batch = [events[i].copy() for i in (0, 1, 5, 6, 2, 3, 8, 9)]
    for data in (ledger, list(reversed(ledger))):
        info, _ = check.check(batch, data)
        assert info[-1] == 0
    with pytest.raises(ValueError):
        check.check(events, list(reversed(ledger)))
    with pytest.raises(ValueError):
        check.check(batch, [ledger[1], ledger[1]])
    batch[3]["id"] = batch[1]["id"]
    with pytest.raises(ValueError):
        check.check(batch, ledger)


def test_position_does_not_change_the_message_or_permissions():
    from scripts import dispatch_note_positions as p

    assert p.preface("B") == ""
    assert p.preface("C").count(p.reader.PROMPT) == 1
    pages = {"recent": "v2", "older": "v1"}
    for arm in ("B", "C"):
        config = {"pages": pages, "prompted": arm == "B"}
        ok, text = p.reader.reply(config, [], {"period": "recent"})
        assert ok and (text + p.preface(arm)).count(p.reader.PROMPT) == 1
    for task in ("checkout", "product"):
        order = [arm for t, arm in p.jobs().values() if t == task]
        assert sorted(order) == list("BBCC") and order == order[::-1]


def test_empty_notes_and_shared_call_are_not_sent_to_blind_readers():
    from scripts import dispatch_note_positions as p

    entries = {
        k: ([None] * 10 + [separate], {"note": note})
        for k, separate, note in (("1", 0, "x"), ("2", 1, "y"), ("3", 1, ""))
    }
    assert p.deck(entries, "a") == {"1": "2"}


def test_position_outcome_distinguishes_opportunity_from_coverage():
    import csv

    from scripts import dispatch_note_positions as position

    with position.TABLE.with_name("DISPATCH_NOTE_POSITIONS.csv").open(
        encoding="utf8", newline=""
    ) as f:
        rows = list(csv.DictReader(f))
    assert {r["session"]: (r["task"], r["arm"]) for r in rows} == position.jobs()
    assert len(rows) == 8 and all(r["calls"] == "2" for r in rows)
    assert [r["session"] for r in rows if r["separate"] == "0"] == ["1"]
    assert all(
        (r["note"], r["a"], r["b"])
        == (("1", "F", "F") if r["separate"] == "1" else ("0", "-", "-"))
        for r in rows
    )
    assert [sum(int(r["tokens"]) for r in rows if r["arm"] == arm) for arm in "BC"] == [
        168182,
        179862,
    ]
