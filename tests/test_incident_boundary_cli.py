"""The real CLI check itself can be verified with short offline fixtures."""

import json

import pytest

from scripts import incident_boundary_cli as c


def sample(folder, *, parallel, keep=True):
    h = c.h
    src = c.dataset()
    c.study.validate(src)
    h.put(folder / "source.json", src)
    wrapper = {"id": "w", "type": "tool_call", "tool": "exec"}
    calls = []
    rows = []
    for i, args in enumerate(c.requests()):
        if i == 5 and not keep:
            continue
        ok, body = c.study.reader.reply(src, rows, "inspect", args, i, paged=True)
        receipt = c.study.reader.receipt(rows, "inspect", args, i, ok, body)
        rows.append(receipt)
        h.put(folder / f"{len(rows)}.json", receipt)
        info = {
            "id": str(i),
            "server": "oncall",
            "type": "mcp_tool_call",
            "tool": "inspect",
            "arguments": args,
        }
        calls.append(
            (
                {"type": "item.started", "item": {**info, "status": "in_progress"}},
                {
                    "type": "item.completed",
                    "item": {
                        **info,
                        "status": "completed",
                        "result": {
                            "content": [{"type": "text", "text": body}],
                            "isError": not ok,
                        },
                    },
                },
            )
        )
    inner = calls[1:-1]
    if parallel:
        inner = list(zip(*inner, strict=True))
    events = [
        {"type": "item.started", "item": wrapper},
        *calls[0],
        *[v for group in inner for v in group],
        *calls[-1],
        {"type": "item.completed", "item": wrapper},
        {"type": "turn.completed", "usage": {"input_tokens": 3}},
    ]
    return b"\n".join(h.encode(v).encode() for v in events), src, rows


@pytest.mark.parametrize("parallel", [False, True])
def test_independent_read_of_raw_order_and_saved_sequence(tmp_path, parallel):
    stream, src, rows = sample(tmp_path, parallel=parallel)
    result = c.assess(stream, tmp_path, src, 0)
    assert result["verified"] and result["matches_plan"]
    assert result["ok"] == result["retained"] == 2 and result["extra"] == 8
    assert result["overlaps"] == (28 if parallel else 0)
    assert result["after"] == (0 if parallel else 7)
    order = json.loads((tmp_path / "boundaries.json").read_text())
    assert order == result["positions"]
    order[2]["start"] += 1
    with pytest.raises(ValueError):
        c.compare(stream, rows, order)


def test_missing_query_not_filled_from_schedule(tmp_path):
    stream, src, _ = sample(tmp_path, parallel=True, keep=False)
    result = c.assess(stream, tmp_path, src, 0)
    assert not result["verified"] and not result["matches_plan"]
    assert result["queries"] == 9 and "overlaps" not in result


def test_partial_raw_stream_and_timeout_separate(tmp_path):
    stream, src, _ = sample(tmp_path, parallel=False)
    result = c.assess(stream, tmp_path, src, "timeout")
    assert not result["verified"] and result["matches_plan"]
    (tmp_path / "boundaries.json").unlink()
    result = c.assess(b"\n".join(stream.splitlines()[3:]), tmp_path, src, 0)
    assert result["positions"] is None and not result["verified"]


def test_single_controlled_change_and_no_live_tools():
    src = c.dataset()
    assert len(src["logs"]) == len(src["resources"]["pods"]) == 8
    serial, together = map(c.task, ["serial", "together"])
    assert serial != together
    assert (
        serial.splitlines()[-1] == together.splitlines()[-1] == c.h.encode(c.requests())
    )
    assert c.SEQUENCE == ("serial", "together", "together", "serial")
    with pytest.raises(ValueError):
        c.task("new")


def test_four_actual_cli_exports_versus_the_same_timing_metric():
    data = c.h.get(
        c.Path(__file__).resolve().parents[1] / "docs" / "REJECTED_BOUNDARIES.json"
    )
    assert [r["mode"] for r in data] == list(c.SEQUENCE)
    for r in data:
        assert r["verified"] and r["matches_plan"] and not r["code"]
        assert (r["queries"], r["extra"], r["retained"], r["ok"]) == (10, 8, 2, 2)
        assert "invalid_event" in r["issues"] and "receipt_count" in r["issues"]
        positions = r["positions"]
        assert [p["issued"] for p in positions] == list(range(1, 11))
        assert sorted(v for p in positions for v in (p["start"], p["end"])) == list(
            range(1, 21)
        )
        assert all(p["start"] < p["end"] and p["ok"] != p["extra"] for p in positions)
        assert all(p["extra"] == (2 <= p["issued"] <= 9) for p in positions)
        assert (
            c.boundaries.counts(positions)
            == (r["overlaps"], r["after"])
            == ((0, 7) if r["mode"] == "serial" else (28, 0))
        )
        assert not any(
            s in c.h.encode(r)
            for s in ("command", "key", "Read unavailable", "sample-", "sha256")
        )
