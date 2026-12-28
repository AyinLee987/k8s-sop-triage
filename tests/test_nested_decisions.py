"""Synthetic checks of evidence delivery, scoring, and stage attribution."""

import copy
import json

import pytest

from scripts import harness_session as h
from scripts import nested_decisions as d
from scripts import nested_outcomes as o
from scripts import nested_session as run


def test_only_the_parent_changes():
    batches = d.material()
    assert len(batches) == 16
    assert sorted(run.order()) == sorted(batches)
    for n in range(1, 9):
        first, full = batches[n, "bound"]
        other, missing = batches[n, "unbound"]
        assert first == other
        changed = [(a, b) for a, b in zip(full, missing, strict=True) if a != b]
        assert len(changed) == 1
        [(a, b)] = changed
        assert a["parent"] == first["server"]["span"] != b["parent"]
        assert {**a, "parent": b["parent"]} == b
        x, y = d.reference(first, full)
        assert y in ("SSS", "LLL", "SSL", "SLS", "LSS", "SLL", "LSL", "LLS")
        assert d.reference(other, missing) == (x, x)
        if n in (2, 8):
            assert x == y
        else:
            assert x[:2] == "??"
    assert {d.reference(*batches[i, "bound"])[1] for i in range(1, 9)} == {
        "SSS",
        "LLL",
        "SSL",
        "SLS",
        "LSS",
        "SLL",
        "LSL",
        "LLS",
    }


def test_no_decision_keys_delivered():
    keys = [d.ticket(), d.ticket()]
    first, page = d.material()[1, "bound"]
    message, book = d.make_request(first, page, keys)
    assert keys[0] in message and keys[1] not in message
    assert keys[1] in book[0]["text"] and d.REVIEW == book[1]["text"]
    body = h.encode([message, book])
    assert not any(
        x in body
        for x in (
            "marks",
            "inside",
            "gateway",
            "roundtrip",
            "spans",
            "batch",
            "bound",
            "unbound",
            "schedule",
        )
    )
    assert "ListProducts" in message and h.encode(page) not in message
    assert h.encode(page) in book[0]["text"]


@pytest.mark.parametrize("change", ["trace", "parent", "method", "time", "repeat"])
def test_membership(change):
    first, page = d.material()[4, "bound"]
    row = next(r for r in page if r["trace"] == first["server"]["trace"])
    if change == "repeat":
        with pytest.raises(ValueError):
            d.reference(first, [*page, row])
    elif change == "time":
        row["end_ms"] = first["server"]["start_ms"]
        with pytest.raises(ValueError):
            d.reference(first, page)
    else:
        row[change] = "missing"
        assert d.reference(first, page) == ("??S", "??S")


@pytest.mark.parametrize(
    "a,b,stage,fields",
    [
        ("LSS", "LSS", 1, "cl"),  # guessed correctly before evidence
        ("??S", "LSS", 0, "-"),
        ("??S", "SLS", 2, "cl"),
        ("??L", "SL?", 1, "o"),
        ("???", "???", 0, "-"),  # omission, not a positive claim
        ("SSS", "SSS", 1, "cl"),
    ],
)
def test_first_public_breach(a, b, stage, fields):
    assert d.localize(a, b, ("??S", "LSS")) == (stage, fields)


def test_public_scorer():
    rows = []
    for (n, arm), pair in d.material().items():
        a, b = d.reference(*pair)
        rows.append(
            {
                "request": n,
                "link": arm,
                "view1": a,
                "view2": b,
                "first": a,
                "second": b,
                "review": b,
                "marked": "-",
                "stage": 0,
                "early": 0,
                "fields": "-",
                "digest": h.digest([n, arm]),
                "tokens": 1,
            }
        )
    assert o.summarize(rows)["all"]["clean_resolution"] == 6
    for r in rows[:2]:
        r.update(first="SSL", early=1, fields="cl", stage=1, marked="c")
    rows[2].update(stage=2, marked="o", review="LSS")
    stats = o.summarize(rows)["all"]
    assert stats["with_error"] == stats["intersects"] == 2
    assert stats["distinct_error_requests"] == 1
    assert stats["all_fields"] == 0
    assert stats["false_alarm"] == stats["regressed"] == 1
    rows[1]["view2"] = "LSS"
    with pytest.raises(ValueError):
        o.summarize(rows)
    with pytest.raises(ValueError):
        o.summarize(rows[1:])


def mock_session(folder):
    prompt, replies = d.make_request(
        *d.material()[2, "bound"], [d.ticket(), d.ticket()]
    )
    h.put(
        folder / "input.json", {"prompt": prompt, "model": h.EXECUTOR, "effort": "high"}
    )
    h.put(folder / "replies.json", replies)
    h.put(folder / "schema.json", d.SHAPE)
    h.put(
        folder / "exit.json",
        {"status": 0, "elapsed": 0, "args": h.digest(run.args_for(folder))},
    )
    items = []
    ballot = dict.fromkeys(d.KEYS, d.OPTIONS[0])
    for n, e in enumerate(replies, 1):
        args = {"issued": n, "ticket": e["ticket"], **ballot}
        h.put(
            folder / f"{n}.json",
            {"issued": n, "text": e["text"], "ok": True, "arguments": args},
        )
        items.append(
            {
                "type": "item.completed",
                "item": {
                    "type": "mcp_tool_call",
                    "server": "archive",
                    "tool": "receipt",
                    "arguments": args,
                    "result": {"content": [{"type": "text", "text": e["text"]}]},
                },
            }
        )
    result = {
        **ballot,
        "stage": "0",
        "a": False,
        "b": False,
        "c": False,
        "reason": "ok",
    }
    items.append(
        {
            "type": "item.completed",
            "item": {"type": "agent_message", "text": h.encode(result)},
        }
    )
    items.append(
        {"type": "turn.completed", "usage": {"input_tokens": 17, "output_tokens": 19}}
    )
    return prompt, replies, items


@pytest.mark.parametrize(
    "change", ["reply", "args", "order", "tool", "premature", "none"]
)
def test_audit(tmp_path, change):
    prompt, replies, source = mock_session(tmp_path)
    items = copy.deepcopy(source)
    if change == "reply":
        items[0]["item"]["result"]["content"][0]["text"] = "replacement"
    if change == "args":
        items[1]["item"]["arguments"]["catalog"] = d.OPTIONS[1]
    if change == "order":
        items[1], items[0] = items[0], items[1]
    if change == "tool":
        items.insert(
            0, {"type": "item.completed", "item": {"type": "command_execution"}}
        )
    if change == "premature":
        items[1], items[2] = items[2], items[1]
    (tmp_path / "events.jsonl").write_text(
        "\n".join(json.dumps(r) for r in items), encoding="utf8"
    )
    if change in ("args", "reply"):
        with pytest.raises(ValueError):
            run.verify(tmp_path, prompt, replies)
    else:
        given, proof = run.verify(tmp_path, prompt, replies)
        assert (given is not None) == (change == "none")
        assert proof["usage"]["tokens"] == 36


def test_public_sample_resolution_is_not_correction():
    observed = o.summarize(o.read())
    result = observed["all"]
    assert result["planned"] == result["valid"] == 16
    assert result["clean"] == result["first_exact"] == result["second_exact"] == 16
    assert result["review_exact"] == 16 and not result["false_alarm"]
    assert result["corrected"] == result["regressed"] == 0
    assert result["distinct_error_requests"] == 0
    assert observed["bound"]["clean_resolution"] == 6
    assert observed["unbound"].get("newly_resolvable", 0) == 0
