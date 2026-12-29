"""Cumulative state and visibility guarantees for R222."""

import json
from copy import deepcopy

import pytest

from scripts import monitor_restore as t


def test_all_inputs_locked_before_sol():
    slots, packets, signature = t.prepare()
    assert signature == t.LOCK and len(slots) == 48
    items = t.archive()
    assert sum(len(d["states"]) for d in items.values()) == 291
    assert {k for k, _ in slots.values()} == set(items)
    assert all(
        k[:2] not in packets[i]["input"]["prompt"] for i, (k, a) in slots.items()
    )
    assert len({t.h.digest(p["input"]) for p in packets.values()}) == 48


def test_no_hidden_answers_in_unassisted_prompt():
    case = deepcopy(t.archive()["FL03-r2"])
    plain = t.prompt_input(case, "N")
    helped = t.prompt_input(case, "G")
    assert "same" not in t.h.encode(plain)
    assert "same" in helped["input"]["prompt"]
    case["states"][-1] = case["states"][0]
    assert t.prompt_input(case, "N")["input"] == plain["input"]
    assert t.prompt_input(case, "G")["input"] != helped["input"]


def request(folder, replies, n):
    params = {"name": "receipt", "arguments": {"issued": n}}
    return t.reader.protocol().respond(
        {"method": "tools/call", "params": params, "id": 1}, folder, replies
    )["result"]


@pytest.mark.parametrize(
    "numbers,indices", [([1, 3], [1, 5]), ([3, 1], [4, 5]), ([2, 2], [2, 2])]
)
def test_accumulation_across_reader_restarts(tmp_path, numbers, indices):
    replies = [str(i) for i in range(8)]
    for page, index in zip(numbers, indices, strict=True):
        answer = request(tmp_path, replies, page)
        assert not answer["isError"] and answer["content"][0]["text"] == str(index)
    assert request(tmp_path, replies, 2)["isError"]


@pytest.mark.parametrize("bad", [0, 4, True, "2"])
def test_refusal_counts_as_an_attempt(tmp_path, bad):
    replies = ["0", "1", "2", "3"]
    assert request(tmp_path, replies, bad)["isError"]
    assert request(tmp_path, replies, 2)["content"][0]["text"] == "2"
    assert request(tmp_path, replies, 1)["isError"]


def test_no_page_and_malformed_grid(tmp_path):
    assert request(tmp_path, ["none"], 1)["isError"]
    with pytest.raises(ValueError):
        t.reader.options(["0", "1", "2"], 0)


def test_audit_rejects_individual_instead_of_joint_result(tmp_path):
    replies = ["0", "1", "2", "3"]
    calls = []
    for n in (1, 2):
        resp = request(tmp_path, replies, n)
        calls.append(
            (
                {"start": 3 * n, "end": 3 * n + 1, "issued": n},
                {"issued": n},
                {"status": "completed", "result": resp},
            )
        )
    assert [r["ok"] for r in t.receipts(tmp_path, calls, replies)] == [True, True]
    f = tmp_path / "2.json"
    fake = t.h.get(f)
    fake["text"] = "2"
    f.write_text(json.dumps(fake), encoding="utf8")
    calls[1][2]["result"]["content"][0]["text"] = "2"
    with pytest.raises(ValueError):
        t.receipts(tmp_path, calls, replies)
