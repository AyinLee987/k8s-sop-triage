import csv
import json
from pathlib import Path

import pytest

from scripts import harness_usage as usage


def mock(folder, *, valid=True, tool=False):
    folder.mkdir(parents=True)
    req = {"model": usage.EXECUTOR, "input_hash": "sample"}
    (folder / "input.json").write_text(json.dumps(req))
    counters = {"input_tokens": 140, "cached_input_tokens": 80, "output_tokens": 36}
    if valid:
        data = {**req, "usage": counters, "effort": "high"}
        (folder / "session.json").write_text(json.dumps(data))
    if tool:
        (folder / "completed.json").write_text("{}")
    stream = [{"type": "turn.completed", "usage": counters}]
    if tool:
        stream.insert(
            0, {"type": "item.completed", "item": {"type": "tool_call", "tool": "exec"}}
        )
    (folder / "events.jsonl").write_text("\n".join(map(json.dumps, stream)))


def test_public_usage_balances():
    public = Path(__file__).resolve().parents[1] / "docs" / "HARNESS_USAGE.csv"
    with public.open(encoding="utf8", newline="") as stream:
        rows = list(csv.DictReader(stream))
    totals = usage.totals(rows)
    assert totals["all"]["calls"] == sum(n for _, n in usage.PHASES.values()) == 1550
    assert totals["all"]["invalid"] == 1
    for field in usage.FIELDS[2:]:
        assert (
            totals["all"][field]
            == totals[usage.EXECUTOR][field] + totals[usage.EDITOR][field]
        )
    assert all(
        0 <= int(r["cached_input_tokens"]) <= int(r["input_tokens"]) for r in rows
    )


def test_consumption_even_when_an_answer_is_invalid(tmp_path):
    mock(tmp_path / "one" / "old")
    mock(tmp_path / "two" / "new", valid=False, tool=True)
    rows = usage.aggregate(tmp_path, {"one": ("01", 1), "two": ("01", 1)})
    assert len(rows) == 1
    assert usage.totals(rows)["all"] == {
        "calls": 2,
        "invalid": 1,
        "input_tokens": 280,
        "cached_input_tokens": 160,
        "output_tokens": 72,
    }
    with pytest.raises(ValueError):
        usage.aggregate(tmp_path, {"one": ("01", 2)})


def test_missing_unsupported_and_duplicate_calls(tmp_path):
    folder = tmp_path / "call"
    mock(folder, valid=False)
    with pytest.raises(ValueError):
        usage.ledger(folder)
    data = folder / "events.jsonl"
    data.write_text(data.read_text() + "\n" + data.read_text())
    with pytest.raises(ValueError, match="exactly one"):
        usage.ledger(folder)


def test_modified_usage_and_wrong_model(tmp_path):
    folder = tmp_path / "call"
    mock(folder)
    session = folder / "session.json"
    data = json.loads(session.read_text())
    data["usage"]["input_tokens"] += 1
    session.write_text(json.dumps(data))
    with pytest.raises(ValueError, match="disagrees"):
        usage.ledger(folder)
    (folder / "input.json").write_text(json.dumps({"model": "other"}))
    with pytest.raises(ValueError, match="model"):
        usage.ledger(folder)
