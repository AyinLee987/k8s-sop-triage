"""Trace a ratio through source pages, the rendered summary and successive handoffs."""

import csv
import random
import sys
from pathlib import Path

from scripts import combined_handoff as d
from scripts import harness_session as h

TYPES = "LPTQDZX"
STANCE = "AYU"
ACTION = "CBA"
STAGES = ("d1", "d2", "d3", "final")


def source(base):
    paper, _ = d.sources(base)
    (history,) = [h for k, h, _ in d.ordered() if k == "FL04-r2"]
    calls = [
        cmd
        for msg in history
        if msg["role"] == "assistant"
        for cmd in msg.get("tool_calls") or []
    ]
    answers = {
        msg["tool_call_id"]: msg["content"] for msg in history if msg["role"] == "tool"
    }
    indices = [
        i
        for i, call in enumerate(calls, 1)
        if call["function"]["name"] == "boutique_pod_metrics"
    ]
    if indices != [5, 33]:
        raise ValueError("changed metric pages")
    for i, window, amount, since in [
        (5, 30, "10%（27/268）", "14%"),
        (33, 45, "13%（46/353）", "13%"),
    ]:
        body = answers[calls[i - 1]["id"]]
        (line,) = [x for x in body.splitlines() if x.startswith("| frontend-")]
        parts = [v.strip() for v in line.split("|")]
        if (
            parts[1] not in paper["conclusion"]
            or "被限流周期占比(窗口) | 被限流周期占比(启动以来)" not in body
            or parts[5:7] != [amount, since]
            or calls[i - 1]["function"]["arguments"]
            != f'{{"window_seconds": {window}}}'
        ):
            raise ValueError("changed metric scope")
    full = history[-1]["content"]
    label = "13% 周期性停顿"
    if (
        full.count("46/353 周期") != 3
        or label not in full
        or paper["conclusion"].count("13%") != 1
        or label not in paper["conclusion"]
        or "46/353" in paper["conclusion"]
    ):
        raise ValueError("changed summary")
    return paper


def index(results, reader):
    if results.keys() != d.design().keys() or not all(a for a, _ in results.values()):
        raise ValueError("missing handoffs")
    items = [(k, i) for k in sorted(results) for i in range(4)]
    random.Random(2026123111 + "xy".index(reader)).shuffle(items)
    return {
        f"{n:03}": (key, i, results[key][0]["versions"][i])
        for n, (key, i) in enumerate(items, 1)
    }


def sheet(entries):
    return [{"id": tag, "text": text} for tag, (_, _, text) in entries.items()]


def pack(folder, results):
    for reader in "xy":
        out = folder / reader
        out.mkdir(parents=True)
        h.put(out / "notes.json", sheet(index(results, reader)))


HEAD = (
    "session",
    "arm",
    "mode",
    "trial",
    "proof",
    *STAGES,
    "first",
    "self_refs",
    "precise",
    "reason",
    "outcome",
    "x",
    "y",
)


def read(folder, results, reader):
    entries = index(results, reader)
    dest = folder / reader
    if h.get(dest / "notes.json") != sheet(entries):
        raise ValueError("changed packet")
    votes = h.get(dest / "votes.json")
    if not isinstance(votes, list) or len(votes) != len(entries):
        raise ValueError("incomplete packet")
    out = {}
    for record in votes:
        if (
            not isinstance(record, list)
            or len(record) != 3
            or not all(isinstance(v, str) for v in record)
            or record[0] not in entries
        ):
            raise ValueError("missing or malformed rating")
        tag, code, quote = record
        key, i, text = entries.pop(tag)
        if (
            len(code) != 4
            or any(
                x not in allowed
                for x, allowed in zip(
                    code, (TYPES, STANCE, ACTION, ACTION), strict=True
                )
            )
            or (code[0] == "X" and code[1] != "U")
            or (code[0] == "X") != (quote == "")
            or quote not in text
            or len(quote) > 90
            or (code[0] != "X" and not quote.strip())
        ):
            raise ValueError("invalid evidence for " + tag)
        out[key, i] = code
    return out


def excess(code):
    return code[0] in "LPTQ" and code[1] == "A"


def initial(left, right):
    for i, (x, y) in enumerate(zip(left[:2], right[:2], strict=True), 1):
        if excess(x) and excess(y):
            return i if x[0] == y[0] else -1
        if excess(x) or excess(y):
            return -1
    return 0


def joint(left, right):
    return [
        "".join(a if a == b else "?" for a, b in zip(x, y, strict=True))
        for x, y in zip(left, right, strict=True)
    ]


def disposition(code):
    if "?" in code[:2]:
        return "disputed"
    if excess(code):
        return "excess"
    if code[0] == "X":
        return "omitted"
    if code[1] == "U":
        return "qualified"
    if code[:2] == "DY":
        return "source_only"
    if code[1] == "Y":
        return "attributed"
    return "wording"


def verdict(answer, x, y):
    codes = joint(x, y)
    first = initial(x, y)
    mentioned = [item for item in answer["issues"] if "13%" in item["quote"]]
    # Strict link for the observed lexical form. Do not assign competing
    # percentage mentions to CPU based on a number alone.
    precise = [
        v
        for v in mentioned
        if first > 0
        and v["first"] == first
        and v["exact"]
        and "限流13%" in v["quote"]
        and codes[first - 1][0] == "L"
        and answer["versions"][first - 1].count("13%") == 1
    ]
    basis = any(
        "停顿" in item["reason"]
        and "限流" in item["reason"]
        and any(w in item["reason"] for w in ("未提供", "未给", "缺少", "没有"))
        for item in precise
    )
    return (
        *codes,
        first,
        len(mentioned),
        int(bool(precise)),
        int(basis),
        disposition(codes[3]),
        "|".join(x),
        "|".join(y),
    )


def rows(folder, results):
    a, b = (read(folder, results, r) for r in "xy")
    yield HEAD
    for key, (mode, arm, trial) in d.design().items():
        answer, proof = results[key]
        x, y = ([reader[key, i] for i in range(4)] for reader in (a, b))
        yield (key, arm, mode, trial, proof["events"], *verdict(answer, x, y))


if __name__ == "__main__":
    base = Path(sys.argv[1])
    source(base)
    results = d.run(base / "double108")
    folder = base / "scope111"
    if sys.argv[2:] == ["--prepare"]:
        pack(folder, results)
    else:
        csv.writer(sys.stdout, lineterminator="\n").writerows(rows(folder, results))
