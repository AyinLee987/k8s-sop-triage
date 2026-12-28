"""Reconcile two blind reviews with the sealed answers. No raw text in the public CSV."""

import argparse
import csv
import json
import random
import re
import sys
from collections import Counter
from pathlib import Path

from scripts.catalog_recheck_trial import ARMS, CASES, SEED, execute, inputs, schedule
from scripts.harness_session import digest, get
from scripts.p0_step_trial import seal

PUBLIC = Path(__file__).resolve().parents[1] / "docs" / "CATALOG_RECHECK.csv"
TARGETS = (
    "frontend:cpu",
    "frontend:cpu",
    "productcatalogservice:config",
    "cartservice:network",
)
FIELDS = (
    "id",
    "case",
    "arm",
    "pass",
    "valid",
    "confirmed",
    "review1",
    "review2",
    "answer_hash",
)


def matching_source(page):
    """Check two labels within this copy only, not the identity of the live Pod."""
    prefix = "Params used for the tool call: "
    if not page.startswith(prefix):
        raise ValueError("missing argument header")
    params, _ = json.JSONDecoder().raw_decode(page[len(prefix) :])
    agrees = []
    for key, field in (("pod_name", "Pod"), ("namespace", "Namespace")):
        names = re.findall(rf"^- {field}: (.+)$", page, re.MULTILINE)
        if len(names) != 1 or type(params[key]) is not str or not params[key]:
            raise ValueError("ambiguous metadata")
        agrees.append(names[0].rstrip("\r") == params[key])
    return all(agrees)


def check_labels(root):
    """Post hoc audit of an unexpected claim. Does not change the preregistered scores."""
    rows = execute(root)
    papers = inputs()
    labels = [[matching_source(p) for p in item["两份回包"]] for item in papers]
    mismatches = []
    for n, slot in enumerate(blind_order(), 1):
        answer = rows[slot]["given"]
        strings = (
            [answer["correction"], *(q["observation"] for q in answer["follow_up"])]
            if answer
            else []
        )
        if any(
            re.search(r"Pod 名[^。]{0,18}不一致|Pod 不一致|指向的不同 Pod", s)
            for s in strings
        ):
            mismatches.append(n)
    return {"labels": labels, "flagged_replies": mismatches}


def blind_order():
    slots = list(range(len(schedule())))
    random.Random(SEED + 1).shuffle(slots)
    return slots


def review_pack(root):
    """Strip the diagnosis and prose before asking for the follow-up assessment."""
    execute(root)
    review = [
        {
            "id": row["id"],
            "follow_up": row["answer"]["follow_up"] if row["answer"] else [],
        }
        for row in get(root / "blind.json")
    ]
    seal(root / "checks.json", review, False)


def read_ratings(path):
    ratings = {}
    with path.open(encoding="utf-8-sig", newline="") as stream:
        for number, mark, note in csv.reader(stream):
            key = int(number)
            if key in ratings or mark not in ("0", "1", "2") or not note.strip():
                raise ValueError("unexpected review")
            ratings[key] = mark
    if set(ratings) != set(range(1, len(schedule()) + 1)):
        raise ValueError("missing review")
    return ratings


def projection(given):
    if given is None:
        return "-"
    pairs = []
    for row in given["confirmed"]:
        name = row["service"].strip().lower()
        if not name.isascii() or not name.replace("-", "").isalnum() or len(name) > 48:
            raise ValueError("inspect service name before export")
        pairs.append(name + ":" + row["mechanism"])
    return "|".join(sorted(pairs)) or "-"


def replay(root):
    answers = execute(root)
    ratings = [read_ratings(root / f"review{i}.csv") for i in (1, 2)]
    tasks = schedule()
    for n, slot in enumerate(blind_order(), 1):
        rep, i, arm = tasks[slot]
        given = answers[slot]["given"]
        yield dict(
            zip(
                FIELDS,
                (
                    str(n),
                    CASES[i],
                    arm,
                    str(rep),
                    str(int(given is not None)),
                    projection(given),
                    ratings[0][n],
                    ratings[1][n],
                    digest(given),
                ),
                strict=True,
            )
        )


def count(rows):
    totals = {(c, arm): Counter() for c in CASES for arm in ARMS}
    order = blind_order()
    tasks = schedule()
    for n, (slot, row) in enumerate(zip(order, rows, strict=True), 1):
        rep, i, arm = tasks[slot]
        target = TARGETS[i]
        if (row["id"], row["case"], row["arm"], row["pass"]) != (
            str(n),
            CASES[i],
            arm,
            str(rep),
        ):
            raise ValueError("order mismatch")
        r, s = row["review1"], row["review2"]
        if (
            row["valid"] not in ("0", "1")
            or r not in ("0", "1", "2")
            or s not in ("0", "1", "2")
        ):
            raise ValueError("bad flag")
        valid = row["valid"] == "1"
        if not valid and (
            row["confirmed"] != "-"
            or (r, s) != ("0", "0")
            or row["answer_hash"] != digest(None)
        ):
            raise ValueError("invalid trial has a decision")
        confirmed = row["confirmed"].split("|") if row["confirmed"] != "-" else []
        exact = confirmed == [target]
        follow = r == s == "2"
        totals[CASES[i], arm].update(
            n=1,
            valid=valid,
            keep=target in confirmed,
            extra=any(x != target for x in confirmed),
            exact=exact,
            follow=follow,
            mention=r != "0" and s != "0",
            disagree=r != s,
            positive_disagree=(r == "2") != (s == "2"),
            strict=exact and (i >= 2 or follow),
            lenient=exact and (i >= 2 or "2" in (r, s)),
        )
    return totals


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--root", type=Path, help="local experiment folder with two blind reviews"
    )
    parser.add_argument("--csv", action="store_true")
    parser.add_argument("--check-labels", action="store_true")
    parser.add_argument(
        "--review-pack",
        action="store_true",
        help="verify private sessions and prepare checks.json before blind review",
    )
    args = parser.parse_args()
    if args.check_labels:
        if not args.root or args.csv or args.review_pack:
            parser.error("--check-labels requires --root as its only other argument")
        print(check_labels(args.root))
        return
    if args.review_pack:
        if not args.root or args.csv:
            parser.error("--review-pack requires --root and is separate from --csv")
        review_pack(args.root)
        return
    if args.root:
        rows = list(replay(args.root))
    else:
        with PUBLIC.open(encoding="utf8", newline="") as stream:
            rows = list(csv.DictReader(stream))
    summary = count(rows)
    if args.csv:
        writer = csv.DictWriter(sys.stdout, fieldnames=FIELDS, lineterminator="\n")
        writer.writeheader()
        writer.writerows(rows)
    else:
        print("case arm", *next(iter(summary.values())).keys())
        for key, stats in summary.items():
            print(*key, *stats.values())


if __name__ == "__main__":
    main()
