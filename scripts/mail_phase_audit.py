"""R295. Join serial synthetic orders, dummy receipts and loopback method timings.

No request identifiers or absolute clocks leave the private replay. Wait
controls are checked separately and are never supplied to phase classifiers.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

from scripts import (
    checkout_clock_bounds as bounds,
)
from scripts import (
    checkout_probe_marks as markers,
)
from scripts import (
    harness_session as h,
)
from scripts import (
    mail_phase_capture as cap,
)
from scripts import (
    mail_phase_score as score,
)
from scripts import (
    mail_receipt_boundary as boundary,
)

client, mail, need = cap.client, cap.mail, cap.need
DOC = Path(__file__).resolve().parents[1] / "docs" / "MAIL_PHASES.json"
DIGEST = "81271a19920d9c9f4ff7fdcce4a0543b3d73449f2a4d96a1991f37932a530375"
METHODS = ("GetCart", "EmptyCart", "SendOrderConfirmation")
SLEEPS = {
    "N": [0, 0, 0],
    "C": [185, 0, 0],
    "E": [0, 185, 0],
    "R": [0, 0, 185],
    "CE": [92, 93, 0],
    "CR": [92, 0, 93],
}


def suffix(stream, previous):
    need(stream.startswith(previous + "\n"))
    return stream[len(previous) + 1 :]


def observer(stream, expected):
    lines = stream.splitlines()
    need(len(lines) == 3 * len(expected))
    idx = iter(lines)
    out = {}
    for key, digest in expected:
        need(key not in out and re.fullmatch("[a-f0-9]{64}", digest))
        spans = []
        for method in METHODS:
            label, action, elapsed, before, after, order = json.loads(next(idx))
            need(
                label == key
                and action == method
                and order == (digest if method == METHODS[-1] else "")
            )
            need(
                all(type(n) is int and n >= 0 for n in (elapsed, before, after))
                and elapsed > before + after
            )
            spans.append([elapsed, before, after])
        out[key] = spans
    return out


def receipts(page, keys):
    stamps = []
    for line in page.splitlines():
        if mail.MESSAGE in line:
            recipient, ns, _ = boundary.parse(line, cap.lab.PODS["E"], "emailservice")
            need(
                len(stamps) < len(keys)
                and recipient == keys[len(stamps)] + "@example.invalid"
            )
            stamps.append(ns)
    need(len(stamps) == len(keys))
    return stamps


def replay(folder):
    first = h.get(folder / "baseline.json")
    mail.verify(first["mail"])
    need(first["observer"] == dict.fromkeys("AB", "READY"))
    prev = first
    stream = []
    ids = set()
    for stage in range(4):
        p = h.get(folder / f"phase-{stage}.json")
        data = json.loads(p["client"], object_pairs_hook=markers.fields)
        need(set(data) == {"payload", "ids", "clocks"})
        traffic = client.parse(h.encode(data["payload"]))
        need(
            traffic["stage"] == stage
            and traffic["missed"] == traffic["failed"] == 0
            and traffic["valid"]
        )
        parts = data["payload"][-1]
        need(len(data["clocks"]) == len(parts) == len(data["ids"]))
        ids.update(data["ids"])
        need(len(ids) == len(stream) + len(parts))
        calls = [(r[1], client.user(stage, r[0]), r[4]) for r in parts]
        mail.verify(p["mail"], stage)
        recv = receipts(suffix(p["mail"], prev["mail"]), [key for _, key, _ in calls])
        spans = {}
        for side in "AB":
            expected = [
                (key, i)
                for (s, key, _), i in zip(calls, data["ids"], strict=True)
                if s == side
            ]
            spans.update(
                observer(suffix(p["observer"][side], prev["observer"][side]), expected)
            )
        texts = {s: suffix(p["checkout"][s], prev["checkout"][s]) for s in "AB"}
        stamps = markers.bind(texts, calls, wall_origin=0)
        for row, time, clock, receipt in zip(
            parts, stamps, data["clocks"], recv, strict=True
        ):
            seq, side, late, _, elapsed, ok = row
            need(ok)
            bounds.classify(time, clock, elapsed)
            begin, paid, sent = time
            entry = {
                "stage": stage,
                "seq": seq,
                "side": side,
                "late_ns": late,
                "rpc_ns": elapsed,
                "bracket": [clock[0], clock[4] - clock[1], clock[5], begin - clock[1]],
                "before_ns": paid - begin,
                "paid_ns": sent - paid,
                "tail_ns": sent - receipt,
                "spans": spans[client.user(stage, seq)],
            }
            stream.append(entry)
        prev = p
    need(len(stream) == len(ids) == 80)
    return stream


def measured(item, arm):
    (get, g1, g2), (clear, c1, c2), (send, m1, m2) = item["spans"]
    need(all(type(n) is int and n >= 0 for span in item["spans"] for n in span))
    need(get > 0 and g1 == g2 == c2 == 0 and clear > c1 and send > m1 + m2)
    for actual, target in zip((c1, m1, m2), SLEEPS[arm], strict=True):
        need(actual >= target * 10**6 if target else actual == 0)
    need(
        all(
            type(item[k]) is int
            for k in ("before_ns", "paid_ns", "rpc_ns", "tail_ns", "late_ns")
        )
    )
    need(item["before_ns"] > 0 and 0 <= item["late_ns"] <= 100_000_000)
    reasons = set(clock_check(item)["reasons"]) - {"threshold"}
    if item["paid_ns"] < 0:
        need({"clock_shift", "marker_order"} <= reasons)
    else:
        need(not reasons)
    need(item["before_ns"] + item["paid_ns"] <= item["rpc_ns"] + markers.LIMIT)
    return {
        **{k: item[k] for k in ("stage", "seq", "side", "paid_ns", "tail_ns")},
        "arm": arm,
        "cart_ns": clear,
        "mail_ns": send,
    }


def clock_check(item):
    left, wall, right, start = item["bracket"]
    elapsed = item["rpc_ns"]
    paid = start + item["before_ns"]
    return bounds.classify(
        [start, paid, paid + item["paid_ns"]],
        [left, 0, left, left + elapsed, wall, right],
        elapsed,
    )


def rows(entries):
    plan = cap.fixture.schedule()
    out = []
    need(len(entries) == 80)
    seqs = [(i, j) for i in range(4) for j in range(26 if i else 2)]
    for item, (i, j) in zip(entries, seqs, strict=True):
        need(
            set(item)
            == {
                "stage",
                "seq",
                "side",
                "late_ns",
                "rpc_ns",
                "bracket",
                "before_ns",
                "paid_ns",
                "tail_ns",
                "spans",
            }
        )
        need(
            type(item["stage"]) is type(item["seq"]) is int
            and (item["stage"], item["seq"]) == (i, j)
        )
        need(item["side"] == client.direction(i, j))
        sample = measured(item, plan[client.user(i, j)])
        if j >= 2:
            out.append(sample)
        else:
            need(sample["arm"] == "N" and item["late_ns"] == 0)
    return out


def analyze(entries):
    samples = rows(entries)
    return score.summarize(samples)


def recover(root):
    d = root / "isolated295"
    need(h.get(d / "completed.json") == {"collected": 80, "unchanged": True})
    closure = h.get(d / "closed.json")
    need(closure == {"temporary_nodes": 0, "original_ready_and_unchanged": 15})
    entries = replay(d)
    return {"cleanup": closure, "entries": entries, "summary": analyze(entries)}


def check():
    data = h.get(DOC)
    need(h.digest(data) == DIGEST and analyze(data["entries"]) == data["summary"])
    return data


if __name__ == "__main__":
    for key, r in check()["summary"]["thresholds"].items():
        print(key, h.encode({"gate": r["gate"], "overall": r["overall"]}))
