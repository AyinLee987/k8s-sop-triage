"""Read-only replay of existing checkout warnings against earlier exclusion passages."""

from __future__ import annotations

import argparse
import json
import re
from collections import Counter
from statistics import median

from scripts import exclusion_line_eval as audit
from scripts import harness_session as h
from scripts import log_source_claims as originals
from triage import (
    decision_previews,
    holmes_io,
    log_funnel,
    log_preview,
    log_stages,
    payment_review,
    query_review,
    tool_coach,
    turn_replay,
)

OUTPUT = audit.OUTPUT.with_name("EXCLUSION_TRIGGERS.json")
FIELD = re.compile(r"not_causes\.(0|[1-9][0-9]*)\.why")
MESSAGE = re.compile(r'("message"\s*:\s*")((?:[^"\\]|\\.)*)(")')


def need(ok):
    if not ok:
        raise ValueError("inconsistent archived trigger or control")


def fields(preview, n):
    need(preview and preview["last"] == "answer" and preview["scope"] == "fields")
    if "checkout_check" not in preview:
        return []
    note = preview["checkout_check"]
    need(
        note["state"] == "check_only"
        and note["turn"] == preview["turns"]
        and note["questions"]
    )
    result = set()
    for q in note["questions"]:
        match = FIELD.fullmatch(q["field"])
        need(match and int(match[1]) < n)
        result.add(int(match[1]) + 1)
    return sorted(result)


def mask_lines(text):
    """Hide message values only. Keep every wrapper, row, time and non-message field."""

    def hide(m):
        return m[1] + "_" * len(m[2]) + m[3]

    changed, n = MESSAGE.subn(hide, text)
    original = text.splitlines()
    need(len(original) == n and changed != text)
    for src, dst in zip(original, changed.splitlines(), strict=True):
        before = holmes_io.parse_object(src)
        after = holmes_io.parse_object(dst)
        need(
            isinstance(before.get("message"), str)
            and before["message"] != after["message"]
            and after == {**before, "message": after["message"]}
        )
    return changed


def logs(history):
    replies = [(i, m) for i, m in enumerate(history) if m["role"] == "tool"]
    for pos, req, reply in tool_coach._arrivals(history[:-1], latest_only=False):
        fn = req["function"]
        if fn["name"] != "fetch_pod_logs":
            continue
        args = query_review._object(fn["arguments"])
        service = log_stages._scope(args)
        state, body = turn_replay.visible_body(args, reply, fn["name"])
        if state != "verified":
            continue
        text, footer = log_preview.split_output(body)
        counts = log_funnel.visible_totals(args, body)
        if not footer or not counts or not text.strip():
            continue
        number, index = next(
            (r, i) for r, (i, v) in enumerate(replies, 1) if v is reply
        )
        need(body.endswith(footer) and counts["shown"] == len(text.splitlines()))
        yield (
            index,
            service,
            text,
            {"issued": pos["issued"], "returned": number, "shown": counts["shown"]},
        )


def hide(history, entry):
    i, _, text, info = entry
    reply = history[i]
    need(reply["content"].count(text) == 1)
    body = reply["content"].replace(text, mask_lines(text))
    masked = list(history)
    masked[i] = {**reply, "content": body}
    other = next(x for x in logs(masked) if x[0] == i)
    need(other[3] == info and other[2] == mask_lines(text))
    return masked


def trigger(history):
    return decision_previews.inspect(history, scope="fields", evidence=True)


def controls(history, report, n):
    note = report["checkout_check"]
    source = note["source"]
    available = list(logs(history))
    (main,) = [x for x in available if x[3]["issued"] == source["issued"]]
    need(
        main[1] == "checkoutservice"
        and all(source[k] == v for k, v in main[3].items())
        and all(
            any(
                holmes_io.parse_object(line)["message"].startswith(token)
                for line in main[2].splitlines()
            )
            for token in payment_review._ORDER
        )
    )
    candidates = [
        x
        for x in available
        if x[1]
        and x[1] != "checkoutservice"
        and all(token.split('"')[0] not in x[2] for token in payment_review._ORDER)
    ]
    other = max(candidates, key=lambda x: x[0])
    result = {}
    for mode, entry in (("basis", main), ("control", other)):
        new = trigger(hide(history, entry))
        need(new and new["turns"] == report["turns"] and new["last"] == "answer")
        result[mode] = {
            **entry[3],
            "groups": fields(new, n),
            "same": new.get("checkout_check") == note,
        }
    return {"visible_from": source["visible_from"], **result}


def run():
    records = []
    expected = audit.prior.hx.original()
    lookup = h.get(audit.OUTPUT)
    for i, (_, history, _) in enumerate(originals.ordered(), 1):
        paper = originals.prose(history)
        need(h.digest(paper) == expected[i - 1]["prose_hash"])
        status, groups, _ = audit.lookup.read(paper)
        recorded = lookup[i - 1]
        need(
            status == recorded["status"]
            and recorded["id"] == i
            and len(groups) == len(recorded["groups"])
        )
        if status == "complete":
            report, reason = holmes_io.diagnosis_block(history[-1]["content"])
            need(reason == status and report["not_causes"] == groups)
        preview = trigger(history)
        suggested = fields(preview, len(groups))
        need(preview["turns"] == int(expected[i - 1]["turns"]) == max(map(int, paper)))
        row = {
            "id": i,
            "turn": preview["turns"],
            "groups": suggested,
            "source": h.digest(paper),
        }
        if suggested:
            row["test"] = controls(history, preview, len(groups))
        records.append(row)
    return records


def summarize(records, lookup):
    refs = audit.prior.annotations()
    expected = audit.prior.hx.original()
    need([r["id"] for r in records] == list(range(1, 25)))
    audit.summary(lookup)
    totals = Counter()
    modes = (
        ("C", 3, False),
        ("C", 1, False),
        ("A", 1, True),
        ("B", 1, True),
        ("C", 1, True),
    )
    result = {}
    for row, hist in zip(records, lookup, strict=True):
        i = row["id"]
        ref = expected[i - 1]
        groups = hist["groups"]
        nums = row["groups"]
        need(row["source"] == ref["prose_hash"] and row["turn"] == int(ref["turns"]))
        need(
            nums == sorted(set(nums))
            and all(type(k) is int and 1 <= k <= len(groups) for k in nums)
        )
        need(bool(nums) == ("test" in row))
        if not nums:
            continue
        totals["alerted"] += 1
        totals["fields"] += len(nums)
        totals["mapped"] += any(groups[k - 1].get("agreed") for k in nums)
        tests = row["test"]
        source = tests["basis"]
        control = tests["control"]
        need(0 < tests["visible_from"] < row["turn"])
        need(
            all(
                type(x[k]) is int and x[k] > 0
                for k in ("shown", "issued", "returned")
                for x in (source, control)
            )
        )
        need(
            source["issued"] != control["issued"]
            and source["returned"] != control["returned"]
        )
        totals["depends"] += int(
            not source["same"]
            and not set(source["groups"]) & set(nums)
            and control["same"]
            and control["groups"] == nums
        )
    for m, k, only in modes:
        hits = []
        counts = []
        for row, hist in zip(records, lookup, strict=True):
            selected = row["groups"]
            lines = set()
            match = False
            for g in hist["groups"]:
                j = g["n"]
                if only and j not in selected:
                    continue
                g = {**g, "n": 1, m: g[m][:k]}
                result_row = audit.score({**hist, "groups": [g]}, refs[row["id"]], m)
                lines.update(tuple(v[:3]) for v in g[m])
                match = match or result_row["matched"]
            if match:
                hits.append(row["id"])
            counts.append(len(lines))
        result[("asked" if only else "all") + m + str(k)] = {
            "hits": hits,
            "lines": sum(counts),
            "median": median(counts),
            "max": max(counts),
        }
    picked = result["askedC1"]
    full = result["allC3"]
    tests_ok = totals["alerted"] > 0 and totals["depends"] == totals["alerted"]
    return {
        **totals,
        **result,
        "case_check": 12 in picked["hits"] and tests_ok,
        "replace": tests_ok
        and set(full["hits"]) <= set(picked["hits"])
        and picked["lines"] < full["lines"],
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--replay", action="store_true")
    options = parser.parse_args()
    records = h.get(OUTPUT)
    if options.replay:
        need(run() == records)
    print(json.dumps(summarize(records, h.get(audit.OUTPUT)), indent=2))


if __name__ == "__main__":
    main()
