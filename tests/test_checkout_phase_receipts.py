"""A failed final self-check cannot erase already verified registrations."""

import pytest

from scripts import checkout_phase_receipts as p


def test_three_even_when_final_is_missing(tmp_path):
    h = p.h
    cases = p.task.examples(p.task.archives())
    cell = next(iter(p.task.design(cases).values()))
    tickets = [str(i) * 16 for i in (1, 2, 3)]
    question, replies = p.task.request(cases, cell, tickets)
    h.put(
        tmp_path / "input.json",
        {"prompt": question, "model": h.EXECUTOR, "effort": "high"},
    )
    h.put(tmp_path / "replies.json", replies)
    events = []
    for i, r in enumerate(replies, 1):
        a = {"issued": i, "ticket": r["ticket"], "note": f"未定第{i}稿"}
        h.put(
            tmp_path / f"{i}.json",
            {"issued": i, "ok": True, "arguments": a, "text": r["text"]},
        )
        events.append(
            h.encode(
                {
                    "type": "item.completed",
                    "item": {
                        "type": "mcp_tool_call",
                        "arguments": a,
                        "result": {"content": [{"type": "text", "text": r["text"]}]},
                    },
                }
            )
        )
    path = tmp_path / "events.jsonl"
    path.write_text("\n".join(events), encoding="utf8")
    assert len(p.receipts(cases, cell, tmp_path)["response"]["notes"]) == 3
    path.write_text("\n".join(events[:2]), encoding="utf8")
    with pytest.raises(ValueError):
        p.receipts(cases, cell, tmp_path)


def test_disposition_of_recorded_drafts():
    cases = p.task.examples(p.task.archives())
    data = p.h.get(p.FILE)
    votes = p.h.get(p.score.FILE)
    result = p.verify(cases, data, votes)
    assert result["without_verified_final"] == ["40"]
    assert result["stages"]["peer"]["changes_after_history"] == 12
    assert result["stages"]["history"]["plan_changes"] == [1, 0]
    data["rows"]["40"]["states"][0] = "opposite"
    with pytest.raises(ValueError):
        p.verify(cases, data, votes)
