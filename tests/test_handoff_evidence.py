"""Synthetic, public tests of retrieval. Never open the private learning data."""

import json
import math

import pytest

from scripts import handoff_evidence as ev


def doc(kind, name, text):
    return {"kind": kind, "object": name, "parts": ev.clip(text)}


def test_earliest_by_kind_and_diverse_positive_only():
    docs = [
        doc("resource", "config", "api"),
        doc("log", "worker-x", "skip"),
        doc("log", "frontend-one", "skip"),
        doc("resource", "config", "api api"),
        doc("log", "worker-y", "many many many api many"),
    ]
    order = ev.select("API API", docs)
    assert order["A"] == [0, 1]
    assert order["B"] == [2, 1]
    assert order["C"] == [3, 0]
    assert order["D"] == [3, 4]
    assert ev.select("api", docs[:-1])["D"] == [3, 0]


def test_no_tokens_and_parallel_order_ties():
    pages = [
        doc("resource", "secret", "same"),
        doc("resource", "r", "same"),
        doc("log", "secret", "not it"),
    ]
    assert ev.select("secret", pages) == {
        "A": [0, 1],
        "B": [2, 0],
        "C": [0, 1],
        "D": [0, 1],
    }
    assert ev.bm25("missing", [[], ["!"]]) == [0, 0]
    with pytest.raises(ValueError):
        ev.select("none", pages[:1])


def test_tokenization_and_nonjoining_with_equal_scores():
    assert list(ev.tokens("A1_key 选择器 X:Y 值")) == [
        "a1_key",
        "选择",
        "择器",
        "x",
        "y",
        "值",
    ]
    assert ev.bm25("app app", [["app"], ["other"]]) == pytest.approx([math.log(2), 0])
    assert ev.bm25("portship", [["port", "ship"]]) == [0]
    assert ev.clip("a" * 12000) == ["a" * 12000]
    assert ev.clip("x" * 6000 + "middle" + "z" * 6000) == ["x" * 6000, "z" * 6000]


def fake(i, body):
    key = f"call{i}"
    name = "kubernetes_jq_query"
    args = {"kind": "pods"}
    meta = {"tool_call_id": key, "tool_name": name}
    call = {"id": key, "function": {"name": name, "arguments": json.dumps(args)}}
    result = {**meta, "result": {"data": body, "status": "success", "params": args}}
    text = (
        ev.tool_evidence._ECHO
        + json.dumps(args)
        + ev.tool_evidence._END
        + ev.tool_evidence._META
        + json.dumps(meta)
        + body
    )
    msg = {"role": "tool", "content": text, "tool_call_id": key}
    return call, result, msg


def test_visibility_dedupes_after_clipping_and_checks_receipt():
    records = [fake(i, "a" * 6000 + str(i) + "b" * 6000) for i in range(2)]
    records.append(fake(2, "different"))
    calls, archive, messages = zip(*records, strict=True)
    history = [
        {"role": "assistant", "tool_calls": calls},
        *reversed(messages),
        {"role": "assistant", "content": "decision"},
    ]
    pages, missing = ev.extract(history, archive)
    assert [r["issued"] for r in pages] == [3, 2]
    assert all(r["available"] == 2 for r in pages)
    assert missing == 0
    archive[2]["result"]["data"] = "disagrees"
    pages, missing = ev.extract(history, archive)
    assert len(pages) == missing == 1


def test_public_outcomes_are_recoverable_from_fixed_pairs():
    import csv

    from scripts import handoff_evidence_eval as review

    with review.DOC.open(encoding="utf8", newline="") as stream:
        data = list(csv.DictReader(stream))
    totals = review.aggregate(data)
    assert [s["both"] for s in totals.values()] == [0, 2, 4, 6]
    assert [s["named"] for s in totals.values()] == [0, 0, 0, 1]
    assert all(s["strict"] == 0 and s["ceiling"] == 8 for s in totals.values())
    assert review.score("FL09-r2", (47, 84)) == (1, 1, 1, 1, 0)
    assert review.score("FL06-r2", (16, 135)) == (1, 1, 1, 0, 0)
    with pytest.raises(ValueError):
        review.score("FL05-r2", (3, 3))
    with pytest.raises(ValueError):
        review.aggregate(data[:-1])
    data[0]["both"] = "1"
    with pytest.raises(ValueError):
        review.aggregate(data)
