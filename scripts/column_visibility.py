"""R347. Compare retained version drops and aligned positive Pod readings."""

from collections import defaultdict

from scripts import version_visibility as prior

VIEWS = ("A", "B", "C", "D", "E", "a", "b")
BASES = ("A", "B", "C", "E")
ALL = ("original", *VIEWS)


def _project(rs, readings, col, new, positives):
    """Check the visible version identities against the same rows before clipping."""
    shown, aliases = [], defaultdict(set)
    for (pos, service, identity, fields), flags in rs:
        token = flags[col]
        if token:
            shown.append((pos, service, token, fields))
            aliases[token].add(identity)
    _, displayed = prior._drop(shown)
    if displayed is None:
        return False, "no_drop"

    # A plausible drop after hiding a conflicting row or third version is invalid.
    # Both displayed versions must map one-to-one to the original pair.
    valid = (
        new is not None
        and aliases[displayed] == {new}
        and all(len(ids) == 1 for ids in aliases.values())
        and set().union(*aliases.values()) == {row[2] for row, _ in rs}
    )
    links = {
        i
        for i, (row, flags) in enumerate(readings)
        if flags[col] == displayed and prior._positive(row)
    }
    if links:
        return valid, "matched" if valid and links <= positives else "mismatch"
    if not valid:
        return False, "unverified_drop"
    if not positives:
        return True, "no_positive"
    if not any(readings[i][1][col] is not None for i in positives):
        return True, "missing_metric"
    return True, "disconnected"


def _service(rs, readings):
    state, new = prior._drop([row for row, _ in rs])
    positives = {
        i
        for i, (row, _) in enumerate(readings)
        if new is not None and row[2] == new and prior._positive(row)
    }
    drops = {"original": new is not None}
    reason = {
        "original": "matched"
        if positives
        else "no_positive"
        if new is not None
        else state
    }
    for col, view in enumerate(VIEWS):
        drops[view], reason[view] = _project(rs, readings, col, new, positives)
    paired = {k: v == "matched" for k, v in reason.items()}
    lost = {k: paired[k] and not paired["D"] for k in BASES}
    return {
        "drop": drops,
        "paired": paired,
        "mismatch": {k: v == "mismatch" for k, v in reason.items()},
        "reason": reason,
        "recovered": paired["original"]
        and paired["D"]
        and not (paired["b"] or paired["E"]),
        "lost_vs": lost,
        "lost": any(lost.values()),
    }


def _counts(items):
    recovered = sorted({name for name, item in items if item["recovered"]})
    return {
        "n": len(items),
        **{
            field: {v: sum(x[field][v] for _, x in items) for v in ALL}
            for field in ("drop", "paired", "mismatch")
        },
        "recovered": sum(x["recovered"] for _, x in items),
        "recovered_reports": recovered,
        "recovered_questions": sorted({name.rsplit("-r", 1)[0] for name in recovered}),
        "lost": sum(x["lost"] for _, x in items),
        "lost_vs": {v: sum(x["lost_vs"][v] for _, x in items) for v in BASES},
    }


def _layer(inputs, records, targets, initial, early):
    counts = {part: dict.fromkeys(ALL, 0) for part in ("rs", "readings")}
    groups = {
        k: [] for k in ("all", "target", "other", "selected", "omitted", "invalid")
    }
    details = {}
    for k in sorted(inputs):
        target = targets[k]
        services = defaultdict(lambda: {"rs": [], "readings": []})
        for part, totals in counts.items():
            for row, flags in zip(inputs[k][part], records[k][part], strict=True):
                if early and row[0][1] > records[k]["cut"]:
                    continue
                services[row[1]][part].append((row, flags))
                totals["original"] += 1
                for name, token in zip(VIEWS, flags, strict=True):
                    if token is not None:
                        if type(token) is not int or token < 0:
                            raise ValueError("invalid version code")
                        totals[name] += 1

        status = None
        if target is not None:
            services[target]  # Include CPU targets even if no records have arrived.
            status = (
                "invalid"
                if initial[k] is None
                else "selected"
                if target in initial[k]
                else "omitted"
            )
        found = {}
        for name, rows in sorted(services.items()):
            result = _service(rows["rs"], rows["readings"])
            groups["all"].append((k, result))
            if name == target:
                groups["target"].append((k, result))
                groups[status].append((k, result))
            else:
                groups["other"].append((k, result))
            if rows["rs"] or name == target:
                found[name] = result
        details[k] = {"target": target, "initial": status, "services": found}
    return {
        "n": len(inputs),
        "rows": counts,
        "details": details,
        **{name: _counts(items) for name, items in groups.items()},
    }


def evaluate(inputs, records, targets, initial):
    """Evaluate formats independently at the initial cut and at handoff."""
    if not inputs.keys() == records.keys() == targets.keys() == initial.keys():
        raise ValueError("different report sets")
    early = _layer(inputs, records, targets, initial, True)
    full = _layer(inputs, records, targets, initial, False)
    missed = early["omitted"]
    safe = all(
        not (x["all"]["mismatch"]["D"] or x["all"]["lost"]) for x in (early, full)
    )
    return {
        "early": early,
        "full": full,
        "recovered": missed["recovered_reports"],
        "recovered_questions": missed["recovered_questions"],
        "advance": len(missed["recovered_questions"]) >= 2 and safe,
    }
