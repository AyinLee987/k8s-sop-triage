"""Evaluate field risks separately from observed execution and next evidence."""

from __future__ import annotations

import argparse
import csv
import sys
from pathlib import Path

from scripts.fl_slice_trial import ARMS, FIXED, RISKS, STATUS, execute
from scripts.p0_step_trial import seal


def unpack(result):
    fields = result["risks"], result["observed"], result["same_page"]
    if (
        not result["reason"].strip()
        or fields[0] not in RISKS
        or fields[1] not in STATUS
        or fields[2] not in ("yes", "no", "unknown")
    ):
        return None, None, None
    return (
        {"none": "", "unknown": None}.get(fields[0], fields[0]),
        None if fields[1] == "unknown" else fields[1],
        {"yes": True, "no": False, "unknown": None}[fields[2]],
    )


def compare(ref, got):
    target, status, has_ports = ref
    risks, observation, visible = got
    return {
        "target": target,
        "detected": risks,
        "reference_status": status,
        "observed": observation,
        "ports_in_reply": has_ports,
        "use_reply": visible,
        "exact": risks == target if target is not None else None,
        "missed": None
        if target is None
        else "".join(k for k in target if k not in (risks or "")),
        "false_alarm": None
        if target is None
        else "".join(k for k in (risks or "") if k not in target),
        "status_ok": observation == status if status is not None else None,
        "reply_ok": visible == has_ports if has_ports is not None else None,
    }


def first(rows):
    result = {"hits": 0, "has_risk": 0, "false_alert": 0, "no_risk": 0, "unknown": 0}

    def batch(group, field):
        batch_time = min((r["visible"] for r in group if r[field]), default=None)
        return {
            (r["issued"], r[field])
            for r in group
            if r["visible"] == batch_time and r[field]
        }

    for case in {r["run"] for r in rows}:
        group = [r for r in rows if r["run"] == case]
        if any(r["target"] is None for r in group):
            result["unknown"] += 1
            continue
        expected, actual = batch(group, "target"), batch(group, "detected")
        if expected:
            result["has_risk"] += 1
            result["hits"] += actual == expected
        else:
            result["no_risk"] += 1
            result["false_alert"] += bool(actual)
    return result


def tally(rows):
    scored = [r for r in rows if r["target"] is not None]
    return {
        "n": len(scored),
        "exact": sum(r["exact"] for r in scored),
        "missed": sum(bool(r["missed"]) for r in scored),
        "false_alarm": sum(bool(r["false_alarm"]) for r in scored),
        "abstained": sum(r["detected"] is None for r in scored),
        "events": {
            k: [
                sum(r["status_ok"] is True for r in rows if r["reference_status"] == k),
                sum(r["reference_status"] == k for r in rows),
            ]
            for k in STATUS[:-1]
        },
        "recovered_fields": {
            k: [
                sum(k in (r["detected"] or "") for r in scored if k in r["target"]),
                sum(k in r["target"] for r in scored),
            ]
            for k in "APR"
        },
        "same_page_hits": sum(
            r["use_reply"] is True and r["ports_in_reply"] is True for r in rows
        ),
        "wrong_reuse": sum(
            r["use_reply"] is True and r["ports_in_reply"] is False for r in rows
        ),
        "first_batch": first(rows),
    }


def evaluate(key, plan, outputs):
    jobs = [j for b in plan["jobs"] for j in b]
    forecasts = {
        (i, arm, rep): unpack(item["result"])
        for (i, arm, rep, _), item in zip(jobs, outputs, strict=True)
    }
    rows = []
    metrics = {}
    groups = [(a, 0) for a in FIXED] + [
        (arm, j) for arm in ARMS for j in (1, 2) if jobs
    ]
    for arm, rep in groups:
        group = []
        for i, ((case, issued, saved, t, v, _), ref, baseline) in enumerate(
            zip(key, plan["labels"], plan["controls"], strict=True)
        ):
            if rep:
                got = forecasts[i, arm, rep]
            elif arm == "combined":
                got = baseline[arm], baseline["observed"], baseline["same_page"]
            else:
                # Mask-only controls do not forecast the execution outcome.
                got = baseline[arm], None, None
            group.append(
                {
                    "run": case,
                    "issued": issued,
                    "archive": saved,
                    "asked": t,
                    "visible": v,
                    "arm": arm,
                    "rep": rep,
                    "parser_abstained": baseline["unparsed"]
                    if arm in ("static", "combined")
                    else None,
                    **compare(ref, got),
                }
            )
        rows.extend(group)
        metrics[f"{arm}-{rep}"] = tally(group)
    return {
        "rows": rows,
        "metrics": metrics,
        "calls": len(outputs),
        "cost": {
            k: round(sum(o[k] for o in outputs), 2)
            for k in ("tokens", "cached", "output", "seconds")
        },
    }


def assess(root, *, audit=True):
    return seal(root / "scores.json", evaluate(*execute(root, audit=True)), audit)


def publish(rows, stream):
    writer = csv.DictWriter(stream, fieldnames=list(rows[0]), lineterminator="\n")
    writer.writeheader()
    for r in sorted(rows, key=lambda r: (r["run"], r["issued"], r["arm"], r["rep"])):
        if r["arm"] in ("errors", "static", "feedback"):
            r = {**r, "status_ok": None, "reply_ok": None}
        writer.writerow(
            {
                k: int(v)
                if type(v) is bool
                else "?"
                if v is None
                else v or "none"
                if isinstance(v, str)
                else v
                for k, v in r.items()
            }
        )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path)
    parser.add_argument(
        "--run", action="store_true", help="allow up to 124 Sol high sessions"
    )
    args = parser.parse_args()
    if args.run:
        execute(args.root, audit=False)
        assess(args.root, audit=False)
    publish(assess(args.root)["rows"], sys.stdout)


if __name__ == "__main__":
    main()
