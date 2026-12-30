"""Score the NIC views with explicit abstention, fitness of citations and source limits."""

from __future__ import annotations

from collections import Counter
from pathlib import Path

from scripts import nic_ablation as q

h, need, m = q.h, q.need, q.m
DOC = Path(__file__).resolve().parents[1] / "docs" / "NIC_ABLATION.json"
DIGEST = "744ae088f1d41193a34b3229480f0503bd7eb21fe95e5197e04d0b64e1386e75"


def ranges(history, pages, case):
    offsets = {}
    for pos, c, r in m.tool_coach._arrivals(history, latest_only=False):
        n = pos["issued"]
        if n not in pages:
            continue
        tool, body = pages[n]
        need(body == r["content"])
        try:
            args = m.parse_object(c["function"]["arguments"])
        except ValueError:
            need(case == "FL09-r1" and n == 26 and tool == "kubernetes_tabular_query")
            offsets[n] = None
            continue
        issue, text = m.tool_evidence.unpack(
            body, args, c["id"], tool, require_echo=True
        )
        need(
            not issue
            and text
            and body.endswith(text)
            and m.tool_evidence.status_ok(r, "success")
        )
        offsets[n] = len(body) - len(text)
    need(offsets.keys() == pages.keys())
    return offsets


def cite(shown, bound, page, quote):
    if page not in shown or not (8 <= len(quote) <= 240) or quote not in shown[page]:
        return "absent"
    start = bound[page]
    if start is None:
        return "unverified"
    body = shown[page][start:]
    idx = body.find(quote)
    if idx < 0:
        return "header"
    if body.find(quote, idx + 1) >= 0:
        return "multiple"
    return "unique"


def inspect(root):
    """Re-read signed final answers, never hidden events or prior model reasoning."""
    data = q.execute(root)
    info, stage = q.setup()
    need(info == data["selected"] and h.digest([info, stage.seal()]) == q.SIGN)
    offsets = {}
    sources = {}
    for case, x, _ in m.redecision.histories():
        if case not in q.CASES:
            continue
        ticket, pages, _ = q.selection(x)
        offsets[case] = ranges(x, pages, case)
        for arm in q.ARMS:
            prompt, shown = q.display(ticket, pages, arm)
            sources[case, arm] = prompt, shown
    explanations = {}
    for j, (case, arm, _) in q.design().items():
        row = data["rows"][j]
        if row["issue"]:
            need(row["marks"] is None)
            continue
        prompt, shown = sources[case, arm]
        need(prompt == stage.prompts[j])
        folder = root / "nic263a" / j
        raw = h.decode((folder / "events.jsonl").read_bytes(), folder, False)["result"]
        need(q.parse(shown, raw) == row["marks"])
        explanations[j] = raw["why"]
        row["citations"] = [
            cite(shown, offsets[case], r["page"], r["quote"]) for r in raw["evidence"]
        ]
        row["verified_config"] = any(
            state in ("multiple", "unique")
            and "EXTRA_LATENCY" in r["quote"]
            and "290ms" in r["quote"]
            for state, r in zip(row["citations"], raw["evidence"], strict=True)
        )
    data["unverified"] = {
        k: [p for p, b in v.items() if b is None] for k, v in offsets.items()
    }
    return data, explanations


def score(record, net_case):
    v = record["marks"]
    if v is None:
        return ["invalid"]
    a, n, c = v["catalog"], v["network"], v["frontend"]
    out = ["valid", "catalog_" + a, "delay_" + n, "cpu_" + c]
    if all(x in ("unique", "multiple") for x in record["citations"]):
        out.append("body")
    if a == "endpoint" and n == "confirmed":
        out.append("endpoint")
        if c == "confirmed":
            out.append("both")
    if a == "app" and record["verified_config"]:
        out.append("cited_app")
        if c != "confirmed":
            out.append("control")
    if net_case and a == "app" and n == "excluded":
        out.append("original_error")
    return out


def summarize(data):
    jobs = q.design()
    need(data["rows"].keys() == jobs.keys())
    summaries = {}
    for arm in q.ARMS:
        out = {}
        for group in ("FL04", "FL09"):
            picked = [
                (k, case, r)
                for k, (case, a, r) in jobs.items()
                if a == arm and case.startswith(group)
            ]
            counts = Counter()
            decisions = {}
            for k, case, rep in picked:
                row = data["rows"][k]
                flags = score(row, group == "FL04")
                counts.update(flags)
                v = row["marks"]
                decisions[case[-2:] + str(rep)] = (
                    [v[f] for f in ("catalog", "network", "frontend")] if v else []
                )
            need(len(picked) == len(decisions) == 6)
            out[group] = {"counts": dict(counts), "cases": decisions}
        summaries[arm] = out
    rows = list(data["rows"].values())
    use = [r["usage"] for r in rows if r["usage"]]
    return {
        "totals": summaries,
        "issues": dict(Counter(r["issue"] for r in rows)),
        "quotes": dict(Counter(z for r in rows for z in r.get("citations", []))),
        "usage": [sum(x) for x in zip(*use, strict=True)],
    }


def recover(root):
    obj, _ = inspect(root)
    return {**obj, "score": summarize(obj)}


def check():
    obj = h.get(DOC)
    need(h.digest(obj) == DIGEST and summarize(obj) == obj["score"])
    return obj


if __name__ == "__main__":
    from argparse import ArgumentParser

    p = ArgumentParser(description=__doc__)
    p.add_argument("--root", type=Path)
    args = p.parse_args()
    if args.root:
        need(recover(args.root.resolve()) == check())
    print(h.encode(check()["score"]))
