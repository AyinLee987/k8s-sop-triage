"""R69. Offline only. Compare target coverage and actual log delivery separately."""

from __future__ import annotations

import argparse
import json
from collections import Counter
from pathlib import Path

from scripts import recovery_logs_trial as recovered
from scripts import restart_owner_trial as owners
from scripts.recovery_holmes import replay_display
from triage.previous_owner import select_owner, stable_owner

LEDGER = Path(__file__).resolve().parents[1] / "docs" / "RECOVERY_ROUTES.json"
MODES = ("all", "server", "preselect", "retry")


def require(ok):
    if not ok:
        raise ValueError("inconsistent ownership replay")


def target(mode, chosen, failed=False):
    if mode not in MODES or type(failed) is not bool:
        raise ValueError("unexpected route")
    if mode == "server":
        return "server"
    if mode == "preselect" or (mode == "retry" and failed):
        return chosen
    return None


def project(before, after):
    """Keep only the first decision and the post-read check in the public record."""
    candidate = select_owner(before)
    return {
        "choice": candidate,
        "checked": stable_owner(before, after, candidate) if candidate else False,
    }


def private_inputs(archive67, archive68, source):
    require(owners.collect(archive67) == owners.load(owners.LEDGER))
    require(recovered.load(archive68, source) == recovered.get(recovered.LEDGER))
    result = {}
    for aux in owners.HELPERS:
        before, after = (
            owners.load(archive67 / aux / (key + ".json"))
            for key in ("before", "after")
        )
        for name in owners.PODS:
            result[aux + "/" + name] = project(before[name], after[name])
    for batch in recovered.get(recovered.LEDGER):
        mode = batch["mode"]
        for stage in batch["records"]:
            raw = recovered.get(archive68 / mode / (stage + ".json"))
            result[mode + "/" + stage] = project(raw["before"], raw["after"])
    return result


def coverage(proof):
    data = owners.load(owners.LEDGER)
    owners.summarize(data)
    totals = {k: Counter() for k in MODES[:-1]}
    for b in data:
        for name, row in b["pods"].items():
            require(row["stable"])
            route = proof[b["aux"] + "/" + name]
            actual = {k for k, _, _, page in row["states"] if page == "exit"}
            declared = {k for k, *_ in row["states"]}
            for mode, c in totals.items():
                pick = target(mode, route["choice"])
                scope = {pick} if pick else declared
                c["planned"] += 1
                c["asked"] += len(scope)
                c["available"] += len(actual)
                c["omitted"] += len(actual - scope)
                c["extra"] += len(scope - actual)
                c["exact"] += scope == actual
                c["isolated"] += bool(pick) and scope == actual
                c["unverified"] += (
                    bool(pick) and mode == "preselect" and not route["checked"]
                )
    return totals


def page_for(p, container):
    """Only accept a successful, clean, source-prefixed recording of this fixture."""
    if (
        not isinstance(p, dict)
        or set(p) != {"code", "out", "err"}
        or type(p["code"]) is not int
        or p["code"] != 0
        or p["err"] != ""
        or not isinstance(p["out"], str)
        or not p["out"].endswith("\n")
        or len(p["out"]) > 4096
    ):
        return None
    for line in p["out"].splitlines():
        m = recovered.LINE.fullmatch(line)
        if not m or m[1] != container:
            return None
    return {"code": 0, "out": p["out"]}


def shown(text):
    raw, sep, _ = text.partition("\n" + "=" * 80 + "\nLOG QUERY METADATA")
    require(sep)
    return Counter(raw.splitlines())


def preserves(prior, current):
    return not (shown(prior) - shown(current))


def compare(b, route, source, *, limit=20):
    """Hold the current stream fixed. Never splice output from a nonzero command."""
    row = b["records"]["recovered"]
    pages = row["pages"]

    def read(page):
        return replay_display(
            source, pages["current"], page, b["start"], b["end"], limit=limit
        )

    ref, original = read(pages["previous"])
    if limit == 20:
        require(ref == row["display"])
    result = {}
    for mode in MODES:
        # The old command's exit status is available to the retry arm only.
        use = target(
            mode, route["choice"], mode == "retry" and pages["previous"]["code"] != 0
        )
        requested = use is not None
        verified = mode == "server" or route["checked"] is True
        chosen = (
            page_for(pages.get("history" if use == "server" else "helper"), use)
            if requested and verified
            else None
        )
        # Never loan the all-container history to an arm that did not read it.
        status, text = (
            (ref, original) if not requested or mode == "retry" else (None, None)
        )
        action = "unavailable" if requested else "original"
        if chosen:
            updated, merged = read(chosen)
            if updated["status"] == "success":
                # Displacement is measured after the fact for direct selection.
                # Only a retry already has the original merged report available.
                intact = preserves(original, merged)
                action = "accepted" if intact else "would_displace"
                if intact or mode != "retry":
                    status, text = updated, merged
        result[mode] = {
            "action": action,
            "selected": use,
            "current_retained": text is not None and preserves(original, text),
            "shown": status["shown"] if status is not None else 0,
            "delivered": status is not None,
            "log_calls": 2 + int(mode == "retry" and requested),
            "state_calls": 2 * int(mode in ("preselect", "retry")),
        }
    return result


def run(root, source):
    proof = private_inputs(root / "restart67" / "accepted", root / "recovery68", source)
    return evaluate(proof, source)


def evaluate(proof, source):
    trace = recovered.get(recovered.LEDGER)
    recovered.summarize(trace, source)
    results = {
        b["mode"]: compare(b, proof[b["mode"] + "/recovered"], source) for b in trace
    }
    tight = {
        b["mode"]: compare(b, proof[b["mode"] + "/recovered"], source, limit=2)
        for b in trace
    }
    return {
        "proof": proof,
        "coverage": coverage(proof),
        "delivery": results,
        "two_lines": tight,
    }


def summary(report):
    proof = report["proof"]
    cases = {
        b["mode"]: b["records"]["recovered"] for b in recovered.get(recovered.LEDGER)
    }
    require(report["coverage"] == coverage(proof))
    require(set(report["delivery"]) == set(recovered.MODES))
    totals = {}
    for mode in MODES:
        c = Counter()
        for name, data in report["delivery"].items():
            entry = data[mode]
            owner = proof[name + "/recovered"]
            failed = cases[name]["pages"]["previous"]["code"] != 0
            require(entry["selected"] == target(mode, owner["choice"], failed))
            require(type(entry["shown"]) is int and 0 <= entry["shown"] <= 1)
            require(
                type(entry["current_retained"]) is bool
                and type(entry["delivered"]) is bool
            )
            if mode == "all":
                require(entry["shown"] == cases[name]["display"]["shown"])
            if (
                entry["selected"]
                and mode in ("preselect", "retry")
                and not owner["checked"]
            ):
                require(entry["action"] == "unavailable")
            require(
                entry["log_calls"]
                == 2 + int(mode == "retry" and bool(entry["selected"]))
            )
            require(entry["state_calls"] == 2 * int(mode in ("preselect", "retry")))
            require(
                entry["action"]
                in ("original", "accepted", "unavailable", "would_displace")
            )
            for key in (
                "shown",
                "log_calls",
                "state_calls",
                "current_retained",
                "delivered",
            ):
                c[key] += entry[key]
            c["lost"] += entry["shown"] < data["all"]["shown"]
            c["gained"] += entry["shown"] > data["all"]["shown"]
        totals[mode] = c
    return {
        "coverage": report["coverage"],
        "delivery": totals,
        "tight": {
            mode: Counter(r[mode]["action"] for r in report["two_lines"].values())
            for mode in MODES
        },
        "transition": proof["main/waiting"],
    }


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--holmes", type=Path)
    g = p.add_mutually_exclusive_group()
    g.add_argument("--emit", type=Path)
    g.add_argument("--source", type=Path)
    a = p.parse_args()
    if (a.emit or a.source) and not a.holmes:
        p.error("provide pinned source with --holmes")
    if a.emit:
        data = run(a.emit, a.holmes)
        summary(data)
        print(json.dumps(data, sort_keys=True, indent=2))
        return
    data = recovered.get(LEDGER)
    if a.source:
        require(run(a.source, a.holmes) == data)
    elif a.holmes:
        require(evaluate(data["proof"], a.holmes) == data)
    print(json.dumps(summary(data), sort_keys=True))


if __name__ == "__main__":
    main()
