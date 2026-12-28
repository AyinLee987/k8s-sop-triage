"""Audit the two independent handoff checks and export only anonymous counters."""

from __future__ import annotations

import argparse
import csv
import sys
from collections import Counter
from pathlib import Path

from scripts import fv_handoff as review
from scripts.fv_secondary_binding import _contains, project
from scripts.fv_secondary_eval import assess, old_grades, sorted_bindings
from scripts.harness_session import encode
from scripts.p0_blind_grade import _targets
from scripts.p0_step_trial import seal


def valid_quote(source, quote, subject):
    return (
        isinstance(quote, str)
        and len(quote.strip()) >= 8
        and quote.strip() != subject
        and quote.strip() not in object_names(source)
        and _contains(source, quote)
    )


def object_names(value):
    if isinstance(value, dict):
        if isinstance(value.get("object"), str):
            yield value["object"]
        for item in value.values():
            yield from object_names(item)
    elif isinstance(value, list):
        for item in value:
            yield from object_names(item)


def claims(paper, decision):
    prose, items = review.fragments(paper)
    if decision.keys() != items.keys():
        raise ValueError("missing or unexpected claim")
    out = {}
    for i, item in items.items():
        pair = []
        for part, material in (("body", prose), ("record", item)):
            v = decision[i][part]
            q = decision[i][part + "_quote"]
            ok = (
                q == "未提及"
                if v == "未提"
                else valid_quote(material, q, item["object"])
            )
            pair.append(v if ok and v in review.STATES else None)
        out[i] = pair
    return out


def regrade(text, answer, result):
    head, block, _ = review.unpack(text)
    roots = block.pop("root_causes")
    appendix = block.pop(review.NOTE)
    sources = {
        "清单": roots,
        "附记": appendix,
        "正文": [head[: head.rstrip().rfind("\n") + 1], block],
    }
    causes, extras = result["causes"], result["extras"]
    truth = _targets(answer)
    if len(causes) != len(truth) or type(result["conflict"]) is not bool:
        raise ValueError("incomplete regrade")
    errors = 0
    for i, claim in enumerate(causes + extras):
        source = claim["source"]
        q = claim["quote"]
        if i < len(causes):
            p, m = claim["position"], claim["mechanism"]
            if (
                claim["target"] != truth[i]["object"]["name"]
                or p not in review.POSITIONS
                or m not in review.MECHANISMS
                or (p == "对") != (m != "-")
            ):
                raise ValueError("inconsistent cause assessment")
        elif source != "清单" or claim["kind"] not in review.KINDS:
            raise ValueError("inconsistent extra")
        n = claim["item"]
        if type(n) is not int:
            valid = False
        elif source == "未提":
            valid = n == 0 and q == "未提及" and claim["position"] == "错"
        elif source == "正文":
            valid = n == 0 and valid_quote(sources[source], q, claim["target"])
        else:
            valid = (
                source in sources
                and 1 <= n <= len(sources[source])
                and valid_quote(sources[source][n - 1], q, claim["target"])
            )
        errors += int(not valid)
    passed = not extras and all(
        g["position"] == "对"
        and (
            g["mechanism"] == "对"
            or (not a["decidable"] and g["mechanism"] == "如实未定")
        )
        for g, a in zip(causes, truth, strict=True)
    )
    return {
        "passed": None if errors else passed,
        "bad_quotes": errors,
        "extra": len(extras),
        "located": sum(g["position"] == "对" for g in causes),
        "cause_sources": "+".join(g["source"] for g in causes),
        "positions": "+".join(g["position"] for g in causes),
        "mechanisms": "+".join(g["mechanism"] for g in causes),
        "conflict": result["conflict"],
    }


def summarize_risk(moves, labels, prose):
    if set(moves) != set(labels) or any(set(pair) != set(moves) for pair in prose):
        raise ValueError("bad claim crosswalk")
    out = Counter(
        dict.fromkeys(
            (
                "moved",
                "invalid_action",
                "true_out",
                "unbound_out",
                "body_attribution",
                "record_attribution",
                "kept_unrelated",
                "kept_record_unrelated",
                "kept_uncertain",
                "moved_pending",
                "body_uncertain",
                "record_uncertain",
                "invalid_claims",
            ),
            0,
        )
    )
    for n, move in moves.items():
        out["invalid_action"] += move is None
        body = [p[n][0] for p in prose]
        record = [p[n][1] for p in prose]
        out["invalid_claims"] += body.count(None) + record.count(None)
        if move is True:
            out["moved"] += 1
            out["true_out"] += labels[n] is False
            out["unbound_out"] += labels[n] is None
            out["body_attribution"] += set(body) == {"归因"}
            out["record_attribution"] += set(record) == {"归因"}
            out["moved_pending"] += set(body) == {"待查"}
            out["body_uncertain"] += len(set(body)) != 1 or body[0] in (None, "不明")
            out["record_uncertain"] += len(set(record)) != 1 or record[0] in (
                None,
                "不明",
            )
        else:
            out["kept_unrelated"] += set(body) == {"无关"}
            out["kept_record_unrelated"] += set(record) == {"无关"}
            out["kept_uncertain"] += any(
                len(set(v)) != 1 or v[0] in (None, "不明") for v in (body, record)
            )
    return dict(out)


def reconcile(lab, parent, root, *, audit=True):
    from scripts.fv_handoff_stats import compare

    papers, bank, texts, plan, observed = review.execute(lab, parent, root, audit=True)
    reviews = {}
    verdicts = {}
    jobs = [job for batch in plan["jobs"] for job in batch]
    for (phase, rep, c, key, _), item in zip(jobs, observed, strict=True):
        if phase == "prose":
            reviews[c, key, rep] = claims(papers[c, key], item["result"])
        else:
            verdicts[c, key, rep] = regrade(texts[c, key], bank[c], item["result"])
    # Read legacy grades only after all masked judgments have been sealed.
    assess(lab, parent, audit=True)
    grades = old_grades(lab)
    bindings = {(c, a): b for c, a, _, b in sorted_bindings(papers, grades)}
    rows = []
    for c, who, arm, actor, code, moves in plan["table"]:
        binding = bindings[c, who]
        old = grades[c, who]["success"]
        projection = project(binding, moves) if moves else [int(old)] * 2
        prose = [reviews.get((c, who, rep), {}) for rep in review.PASSES]
        risk = summarize_risk(moves, binding["labels"], prose)
        for judge in review.PASSES:
            rows.append(
                {
                    "case": c,
                    "author": who,
                    "arm": arm,
                    "actor_rep": actor,
                    "judge_rep": judge,
                    "version": code,
                    "archived": old,
                    "projected_low": projection[0],
                    "projected_high": projection[1],
                    **verdicts[c, code, judge],
                    **risk,
                }
            )
    if len(rows) != 16 * len(review.ARMS) * 4:
        raise ValueError("incomplete sample")
    comparisons = {a: compare(rows, control=a) for a in review.ARMS if a != "path"}
    return seal(
        root / "scores.json",
        {
            "calls": len(jobs),
            "unique": len(texts),
            "cost": {
                k: round(sum(item[k] for item in observed), 2)
                for k in ("tokens", "cached", "seconds", "output")
            },
            "comparisons": comparisons,
            "rows": rows,
        },
        audit,
    )


def publish(rows, stream):
    writer = csv.DictWriter(stream, fieldnames=list(rows[0]), lineterminator="\n")
    writer.writeheader()
    # Within-case ordinals avoid distributing text fingerprints.
    codes = {}
    for r in rows:
        version = codes.setdefault((r["case"], r["version"]), len(codes) + 1)
        writer.writerow(
            {
                k: int(v) if type(v) is bool else v
                for k, v in {**r, "version": version}.items()
            }
        )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("lab", type=Path)
    parser.add_argument("parent", type=Path)
    parser.add_argument("root", type=Path)
    parser.add_argument(
        "--run", action="store_true", help="allow up to 80 Astra high calls"
    )
    parser.add_argument("--csv", action="store_true")
    args = parser.parse_args()
    paths = args.lab, args.parent, args.root
    if args.run:
        review.execute(*paths, audit=False)
        reconcile(*paths, audit=False)
    results = reconcile(*paths)
    if args.csv:
        publish(results["rows"], sys.stdout)
    else:
        print(encode({k: v for k, v in results.items() if k != "rows"}))


if __name__ == "__main__":
    main()
