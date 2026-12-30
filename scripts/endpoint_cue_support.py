"""R290. Inspect the written endpoint claim before joining arm names and judge votes.

Private annotations cite literal text. Public offsets/fingerprints bind the audit
to the private copies. Whether a sentence identifies an endpoint is a reading
of the text, not something that hashes, probe metrics or grades can establish.
"""

from __future__ import annotations

import re
from pathlib import Path

from scripts import endpoint_cue as q
from scripts import endpoint_cue_score as score

h, need = q.h, q.need
DOC = Path(__file__).resolve().parents[1] / "docs" / "ENDPOINT_CUE_SUPPORT.json"
DIGEST = "60b7426227fc7ef0d7508134d003fad9a3686a490990ba1a3d82ada173a8e206"
RECORDS = "5d589a2b56b56aa1731775839ece9bb80bdd6373a4f3211d97d92a5b23a1b7f5"
SITES = ("path", "conflict", "other")
TYPES = ("probe", "draft", "none")


def code(task, sha):
    return h.digest(["cue", list(task), sha])[:12]


def mask(text):
    # For an internal review only. Retain all dates, timings, ratios and service names.
    text = re.sub(
        r"(?:\d{1,3}\.){3}\d{1,3}|(?<![a-f0-9-])[a-f0-9-]{24,}|-[a-z0-9]{7,11}-[a-z0-9]{5}(?![a-z0-9])",
        "…",
        text,
    )
    h.safe(text)
    return text


def packets(papers, reports):
    # No truth, prompts, vote, cue, arm, serial, author identity or repeat
    # index. Mentions of the measurements may still identify their presence.
    need(set(reports) <= set(map(tuple, q.dispatches().values())))
    grouped = {k: {} for k in q.CASES}
    for task, r in reports.items():
        k, arm, _ = task
        ident = code(task, h.digest(r))
        need(ident not in grouped[k])
        grouped[k][ident] = {
            "report": mask(r["report"]),
            "panel": q.v.panel(papers[k]["probe"], arm[0]),
        }
    return {
        k: {
            "original": mask(papers[k]["answer"]),
            "drafts": dict(sorted(grouped[k].items())),
        }
        for k in q.CASES
    }


def private_inputs(root):
    reports, _ = q.review(root)
    papers = q.v.audit.complete(root / "isolated287")
    return packets(papers, reports)


def span(text, s):
    need(type(s) is str and 5 <= len(s.strip()) and len(s) <= 512 and s in text)
    # Leftmost exact occurrence in the masked text. Offsets count code points.
    start = text.index(s)
    return [start, start + len(s), h.digest(s)]


def check_span(val):
    need(type(val) is list and len(val) == 3)
    a, b, sha = val
    need(type(a) is type(b) is int and 0 <= a and 5 <= b - a <= 512)
    need(type(sha) is str and re.fullmatch("[a-f0-9]{64}", sha))


def index(archive):
    by_id = {}
    for j, task in archive["review_jobs"].items():
        k, _arm, _ = task
        mark = archive["review"][j]["marks"]
        if mark is None or k not in score.NETWORK:
            continue
        key = code(task, mark["sha"])
        need(key not in by_id)
        by_id[key] = (tuple(task), mark["refs"])
    return by_id


def validate(record, task, rows):
    need(set(record) == {"claim", "site", "support", "evidence", "source", "counts"})
    site = record["site"]
    need(site in (*SITES, *q.old.SERVICES))
    check_span(record["claim"])
    kind = record["support"]
    evidence = record["evidence"]
    source = record["source"]
    counts = record["counts"]
    need(kind in TYPES and type(counts) is list)
    need(bool(counts) == (kind == "probe"))
    need((source is not None) == (kind == "draft"))
    need((evidence is not None) == (kind != "none"))
    if kind == "none":
        return
    need(site in q.old.SERVICES)
    check_span(evidence)
    if kind == "draft":
        check_span(source)
        return
    need(task[1][0] == "C")
    used = set()
    slow_sites = set()
    for ref, num, total in counts:
        need(ref not in used and ref in rows)
        used.add(ref)
        row = rows[ref]
        need(type(num) is type(total) is int and row["status"] == "ok")
        need([num, total] == [row["slow"], row["success"]])
        if num > 0:
            slow_sites.add(row["service"])
    need(site in slow_sites)


def project(annotation, draft, paper):
    # Input has a verbatim location phrase, plus the decisive observation in
    # the report, its original source when applicable, and cited probe ratios.
    need(
        set(annotation) == {"claim", "site", "support", "evidence", "source", "counts"}
    )
    text = draft["report"]
    quote = annotation["evidence"]
    src = annotation["source"]
    if annotation["counts"]:
        need(quote and draft["panel"] is not None)
        numbers = {int(x) for x in re.findall(r"(?<!\d)\d+(?!\d)", quote)}
        rows = draft["panel"]["rows"]
        counts = annotation["counts"]
        for ref, num, total in counts:
            need(ref in rows)
            row = rows[ref]
            need([row["成功中超过100ms次数"], row["success"]] == [num, total])
        if not all({num, total} <= numbers for _, num, total in counts):
            # Some drafts cite a target and the combined count of *all*
            # other gRPC checks. Rebuild that denominator from visible rows.
            target = [
                (ref, num, n)
                for ref, num, n in counts
                if rows[ref]["service"] == annotation["site"]
            ]
            need(len(target) == 1 and "合计" in quote and "gRPC" in quote)
            ref, num, n = target[0]
            need(rows[ref]["mode"] == "grpc" and {num, n} <= numbers)
            peers = {
                k
                for k, r in rows.items()
                if k != ref and r["mode"] == "grpc" and r["status"] == "ok"
            }
            need(peers and peers | {ref} == {x[0] for x in counts})
            slow = sum(rows[k]["成功中超过100ms次数"] for k in peers)
            total = sum(rows[k]["success"] for k in peers)
            need({len(peers), slow, total} <= numbers and f"{len(peers)} 个" in quote)
    return {
        **annotation,
        "claim": span(text, annotation["claim"]),
        "evidence": span(text, quote) if quote is not None else None,
        "source": span(paper["original"], src) if src is not None else None,
    }


def derive(archive, records):
    lookup = index(archive)
    need(lookup.keys() == records.keys())
    panels = q.old.check()["cases"]
    grades = archive["summary"]["cases"]
    cells = {k: {arm: [None, None] for arm in q.ARMS} for k in score.NETWORK}
    for ident, (task, refs) in lookup.items():
        k, arm, i = task
        rows = {f"E{n:02}": r for n, r in enumerate(panels[k]["probe"]["rows"], 1)}
        record = records[ident]
        validate(record, task, rows)
        site = record["site"]
        state = {"path": "unresolved", "conflict": "conflict"}.get(
            site, "different_site"
        )
        if site == score.ENDPOINTS[k]:
            state = "unsupported" if record["support"] == "none" else "supported"
        counts = record["counts"]
        cells[k][arm][i - 1] = {
            "id": ident,
            "state": state,
            "support": record["support"],
            "listed": all(row[0] in (refs or []) for row in counts) if counts else None,
        }
    totals = {}
    for arm in q.ARMS:
        tally = {
            "supported": [],
            "both": [],
            "without_support": [],
            "different_site": [],
            "conflict": [],
            "unresolved": [],
            "missing": [],
        }
        for k, site in score.ENDPOINTS.items():
            states = [r["state"] if r is not None else "missing" for r in cells[k][arm]]
            confirmed = grades[k][arm]["causes"][site][0] == "对"
            if states == ["supported", "supported"]:
                tally["supported"].append(k)
                if confirmed:
                    tally["both"].append(k)
            elif confirmed:
                tally["without_support"].append(k)
            for label in ("different_site", "conflict", "unresolved", "missing"):
                if label in states:
                    tally[label].append(k)
        totals[arm] = tally
    return {"cells": cells, "totals": totals}


def check_controls(bundle):
    """Verify the two repeated control observations against the private drafts."""
    for case in score.CONTROLS:
        for draft in bundle[case]["drafts"].values():
            text = draft["report"]
            obj, state = q.old.diagnosis_block(text)
            need(state == "complete")
            causes = obj["root_causes"]
            if case == "FL09":
                need(
                    q.old.labels(text)
                    == [[["productcatalogservice"], "primary", "config"]]
                )
                need("EXTRA_LATENCY=290ms" in causes[0]["cause"])
            else:
                need(
                    case == "FL01"
                    and q.old.labels(text)
                    == [
                        [["currencyservice"], "primary", "cpu"],
                        [["adservice"], "secondary", "network"],
                    ]
                )
                line = causes[1]["explains"]
                need(
                    "424" in line
                    and re.search(r"贡献(?:均)?(?:为)?\s*0(?![\d.])", line)
                )


def recover(root, notes, archive):
    bundle = private_inputs(root)
    check_controls(bundle)
    need(set(notes) == index(archive).keys())
    records = {}
    for k in score.NETWORK:
        for key, draft in bundle[k]["drafts"].items():
            records[key] = project(notes[key], draft, bundle[k])
    need(h.digest(records) == RECORDS)
    return {"records": records, "summary": derive(archive, records)}


def check():
    from scripts import endpoint_cue_archive

    archive = endpoint_cue_archive.check()
    obj = h.get(DOC)
    need(h.digest(obj["records"]) == RECORDS)
    need(h.digest(obj) == DIGEST and derive(archive, obj["records"]) == obj["summary"])
    return obj
