"""A proposed second page has no observable effect until a separate review."""

import json
import subprocess
import sys
from itertools import product
from pathlib import Path

import pytest

from triage import monitor_branch_reader as reader

PROPOSAL = ["proposal", "first", "second", "third", "initial"]
REVIEW = ["review", "one", "two", "three", "current"]
BAD = "Invalid receipt request."
OVER = "Receipt budget exhausted."


def request(slot, **extra):
    return {
        "id": 1,
        "method": "tools/call",
        "params": {"name": "receipt", "arguments": {"issued": slot, **extra}},
    }


def check(folder, replies, attempt, slot, expected, **extra):
    result = reader.protocol().respond(request(slot, **extra), folder, replies)[
        "result"
    ]
    ok = expected not in (BAD, OVER)
    assert result == {
        "content": [{"type": "text", "text": expected}],
        "isError": not ok,
    }
    log = json.loads((folder / f"{attempt}.json").read_text(encoding="utf8"))
    assert log == {
        "issued": slot if type(slot) is int else None,
        "ok": ok,
        "text": expected,
    }


@pytest.mark.parametrize("first,draft", list(product(range(1, 5), repeat=2)))
def test_draft_cannot_read_another_page(tmp_path, first, draft):
    check(tmp_path, PROPOSAL, 1, first, PROPOSAL[first])
    assert reader.options(PROPOSAL, 2, first) == [PROPOSAL[first]] * 4
    valid = draft == 4 or (first < 4 and draft != first)
    assert reader.draft_allowed(first, draft, 4) is valid
    check(tmp_path, PROPOSAL, 2, draft, PROPOSAL[first] if valid else BAD)
    check(tmp_path, PROPOSAL, 3, 2, OVER)


@pytest.mark.parametrize("slot", [1, 2, 3, 4])
def test_only_review_applies_the_binding_choice(tmp_path, slot):
    check(tmp_path, REVIEW, 1, slot, REVIEW[slot])
    assert reader.options(REVIEW, 2, slot) == []
    check(tmp_path, REVIEW, 2, 4, OVER)


@pytest.mark.parametrize("bad", [None, False, True, 0, -1, 5, "1", 1.0])
def test_failed_first_attempt_blocks_every_draft(tmp_path, bad):
    check(tmp_path, PROPOSAL, 1, bad, BAD)
    assert reader.options(PROPOSAL, 2, bad) == []
    check(tmp_path, PROPOSAL, 2, 4, BAD)
    check(tmp_path, PROPOSAL, 3, 3, OVER)


def test_extra_arguments_consume_the_only_review_attempt(tmp_path):
    check(tmp_path, REVIEW, 1, 1, BAD, outside=True)
    check(tmp_path, REVIEW, 2, 1, OVER)


@pytest.mark.parametrize(
    "contents", ["", "null", "{}", '{"issued":2,"ok":true,"text":"first"}']
)
def test_partial_or_inconsistent_ledger_cannot_unlock_the_draft(tmp_path, contents):
    (tmp_path / "1.json").write_text(contents, encoding="utf8")
    check(tmp_path, PROPOSAL, 2, 1, BAD)


@pytest.mark.parametrize(
    "bad",
    [
        [],
        ["unknown", *REVIEW[1:]],
        ["proposal", REVIEW[1:]],
        REVIEW[:-1],
        REVIEW + ["x"] * 6,
        ["proposal", "", *REVIEW[2:]],
        ["proposal", 1, *REVIEW[2:]],
        ["review", "x" * 12001, *REVIEW[2:]],
    ],
)
def test_malformed_packets_are_rejected(tmp_path, bad):
    with pytest.raises(ValueError):
        reader.receipt(tmp_path, bad, request(1)["params"])
    assert not list(tmp_path.iterdir())


def test_flat_packet_works_with_the_isolated_stdio_reader(tmp_path):
    packet = ["proposal", *[f"状态{i}" for i in range(1, 9)], "stop"]
    (tmp_path / "replies.json").write_text(json.dumps(packet), encoding="utf8")
    calls = [{"id": 0, "method": "tools/list"}, request(8), request(1)]
    proc = subprocess.run(
        [sys.executable, "-I", "-B", "-S", str(Path(reader.__file__)), str(tmp_path)],
        input="".join(json.dumps(call) + "\n" for call in calls),
        text=True,
        encoding="utf8",
        capture_output=True,
        timeout=10,
        check=True,
    )
    tools, first, draft = [
        json.loads(line)["result"] for line in proc.stdout.splitlines()
    ]
    assert tools["tools"] == [reader.protocol().TOOL]
    assert (
        first
        == draft
        == {
            "content": [{"type": "text", "text": "状态8"}],
            "isError": False,
        }
    )
