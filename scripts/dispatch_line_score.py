"""R430. Compare decisions on one service at one observed cut, in both directions."""

MODELS = ("S", "A")
PHASES = ("E", "L")
MECHANISMS = {"app", "network", "cpu", "config", "other", "unknown"}


def _validate(read):
    if read is None:
        return
    for action, mechanism, line in read.values():
        if (
            action not in ("dispatch", "watch", "exclude")
            or mechanism not in MECHANISMS
            or (action == "dispatch" and mechanism == "unknown")
            or type(line) is not int
        ):
            raise ValueError("invalid R430 read, pass None for failed audits")


def _decision(reads, service, truth):
    if None in reads:
        return {"action": "invalid"}
    items = [r.get(service, ("unlisted", None, None)) for r in reads]
    # A conjectured mechanism on a watch/exclusion is not a dispatch.
    states = [(a, m if a == "dispatch" else None) for a, m, _ in items]
    action, mechanism = states[0] if states[0] == states[1] else ("variable", None)
    picks = [m for a, m in states if a == "dispatch"]
    return {
        "action": action,
        "mechanism": mechanism,
        "lines": [item[2] for item in items],
        "dispatches": len(picks),
        "wrong_reads": sum(m != truth for m in picks),
        "wrong": mechanism != truth if action == "dispatch" else None,
    }


def _row(case, phase, service, truth, batch):
    row = {"case": case, "phase": phase, "service": service, "truth": truth}
    for m in MODELS:
        row[m] = _decision(batch[m], service, truth)
    lines = [
        line for m in MODELS for line in row[m].get("lines", []) if line is not None
    ]
    row["four_listed"] = len(lines) == 4
    row["same_line"] = lines[0] if len(lines) == 4 and len(set(lines)) == 1 else None
    for m, other in (MODELS, MODELS[::-1]):
        here, peer = row[m], row[other]
        kind = None
        if here["action"] == "dispatch":
            if peer["action"] in ("exclude", "watch", "unlisted"):
                kind = peer["action"]
            elif (
                peer["action"] == "dispatch" and peer["mechanism"] != here["mechanism"]
            ):
                kind = "redirect"
        here["alert"] = kind
        here["strict"] = kind is not None and row["same_line"] is not None
    return row


def _alerts(rows, m):
    caught = [r for r in rows if r[m]["wrong"]]
    return {
        "alerts": len(rows),
        "caught": len(caught),
        "disturbed": len(rows) - len(caught),
        "caught_cases": sorted({r["case"] for r in caught}),
        "per_catch": len(rows) / len(caught) if caught else None,
        "by_action": {
            kind: {
                "alerts": sum(r[m]["alert"] == kind for r in rows),
                "caught": sum(r[m]["alert"] == kind for r in caught),
            }
            for kind in sorted({r[m]["alert"] for r in rows})
        },
    }


def _summary(rows, m, invalid):
    valid = [r for r in rows if r[m]["action"] != "invalid"]
    stable = [r for r in valid if r[m]["action"] == "dispatch"]
    targets = [r[m] for r in valid if r["truth"] is not None]
    variable = [r[m] for r in valid if r[m]["action"] == "variable"]
    broad = [r for r in stable if r[m]["alert"]]
    listed = [r for r in broad if r[m]["alert"] != "unlisted"]
    wrong = sum(r[m]["wrong"] for r in stable)
    return {
        "invalid_reads": invalid,
        "stable": len(stable),
        "wrong": wrong,
        "right": len(stable) - wrong,
        "wrong_cases": sorted({r["case"] for r in stable if r[m]["wrong"]}),
        "missed": {
            "targets": len(targets),
            "both": sum(t["dispatches"] == 0 for t in targets),
            "one": sum(t["dispatches"] == 1 for t in targets),
        },
        # An oracle could catch at most one erroneous option per variable target.
        # These are outside the stable-error denominator, not additional hits.
        "variation": {
            "comparable": len(valid),
            "different": len(variable),
            "with_dispatch": sum(v["dispatches"] > 0 for v in variable),
            "wrong_upper": sum(v["wrong_reads"] > 0 for v in variable),
        },
        "line": {
            "four_listed": sum(r["four_listed"] for r in stable),
            "same": sum(r["same_line"] is not None for r in stable),
        },
        "broad": _alerts(broad, m),
        "listed": _alerts(listed, m),
        "strict": _alerts([r for r in listed if r[m]["strict"]], m),
    }


def evaluate(choices, truth):
    """S is primary. A is a separate reverse check.

    Each cut covers the union of listed and injected services, so a true service
    omitted in all four reads still counts. First alerts refer to observed cuts.
    """
    if choices.keys() != truth.keys():
        raise ValueError("R430 case mismatch")
    rows = []
    invalid = dict.fromkeys(MODELS, 0)
    for case in sorted(choices):
        if set(choices[case]) != set(PHASES):
            raise ValueError("R430 phase mismatch")
        seen = set()
        for phase in PHASES:
            batch = choices[case][phase]
            if set(batch) != set(MODELS) or any(len(rs) != 2 for rs in batch.values()):
                raise ValueError("R430 expects two reads per model and phase")
            services = set(truth[case])
            for m, reads in batch.items():
                for read in reads:
                    _validate(read)
                    invalid[m] += read is None
                    if read is not None:
                        services.update(read)
            for service in sorted(services):
                row = _row(case, phase, service, truth[case].get(service), batch)
                for m in MODELS:
                    for field in ("alert", "strict"):
                        key = (m, field, service)
                        row[m]["first_" + field] = (
                            bool(row[m][field]) and key not in seen
                        )
                        if row[m][field]:
                            seen.add(key)
                rows.append(row)
    result = {m: _summary(rows, m, invalid[m]) for m in MODELS}
    primary = result["S"]
    strict, broad = primary["strict"], primary["broad"]
    gate = {
        "has_errors": primary["wrong"] > 0,
        "two_cases": len(strict["caught_cases"]) >= 2,
        "half": primary["wrong"] > 0 and 2 * strict["caught"] >= primary["wrong"],
        "less_work": strict["alerts"] * broad["caught"]
        < broad["alerts"] * strict["caught"],
    }
    return {
        "cases": len(choices),
        "reads_per_model": 4 * len(choices),
        "rows": rows,
        "line": {
            "four_listed": sum(r["four_listed"] for r in rows),
            "same": sum(r["same_line"] is not None for r in rows),
        },
        **result,
        "gate": gate,
        "stop": [k for k, passed in gate.items() if not passed],
        "advance": all(gate.values()),
    }
