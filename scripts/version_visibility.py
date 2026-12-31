"""R346. Check whether a displayed version-to-Pod link survives row alignment."""

from collections import Counter, defaultdict

from scripts import quota_signal

VIEWS = ("clean", "excerpt", "shared")


def _drop(rows):
    if any(not r[2] for r in rows):
        return "missing_version", None
    try:
        state, result = quota_signal.merge(rows)
    except KeyError as exc:
        if exc.args != ("basis",):
            raise
        return "no_basis", None
    return state, result["version"] if result else None


def _positive(row):
    hit, total = row[3:5]
    return hit is not None and total is not None and 0 < hit <= total


def _view(rs, readings, column, new, positives):
    # Oracle: restore the original names on complete rows only. This separates
    # loss of an object or counter from loss of the common identifier.
    kept = [row for row, flags in rs if flags[column] is not None]
    _, retained = _drop(kept)
    readable = {i for i in positives if readings[i][1][column] is not None}

    # Re-run the same drop criteria on the names actually visible in this view.
    shown = []
    identities = defaultdict(set)
    for row, flags in rs:
        token = flags[column]
        if token:
            shown.append((row[0], row[1], token, row[3]))
            identities[token].add(row[2])
    _, token = _drop(shown)
    links = set()
    if token:
        for i, (row, flags) in enumerate(readings):
            if flags[column] == token and _positive(row):
                links.add(i)
                identities[token].add(row[2])

    if links:
        # A hidden conflict, merged versions or an unrelated Pod sharing an alias
        # must not earn a match, even if another Pod happens to be genuine.
        valid = (
            new is not None
            and retained == new
            and links <= positives
            and identities[token] == {new}
            and all(
                len(ids) == 1 and None not in ids and 0 not in ids
                for ids in identities.values()
            )
        )
        return ("matched" if valid else "mismatch"), readable, links
    if not positives:
        reason = "no_original"
    elif retained != new:
        reason = "missing_rs"
    elif not readable:
        reason = "missing_metric"
    else:
        reason = "disconnected"
    return reason, readable, links


def _service(rs, readings):
    state, new = _drop([row for row, _ in rs])
    positives = {
        i
        for i, (row, _) in enumerate(readings)
        if new is not None and row[2] == new and _positive(row)
    }
    views = {
        name: _view(rs, readings, i, new, positives) for i, name in enumerate(VIEWS)
    }
    reason = {name: v[0] for name, v in views.items()}
    matched = {name: value == "matched" for name, value in reason.items()}
    broken = reason["excerpt"] == "disconnected"
    # No credit for replacing an invisible reading with a different positive row.
    common = views["excerpt"][1] & views["shared"][2]
    return {
        "original": bool(positives),
        "state": state if state != "drop" or positives else "no_positive",
        **matched,
        "reason": reason,
        "disconnected": broken,
        "incomplete": reason["excerpt"] in ("missing_rs", "missing_metric"),
        "recovered": broken and matched["shared"] and bool(common),
        "lost": matched["excerpt"] and not matched["shared"],
        "new_mismatch": reason["shared"] == "mismatch"
        and reason["excerpt"] != "mismatch",
    }


def _counts(items):
    fields = (
        "original",
        *VIEWS,
        "disconnected",
        "incomplete",
        "recovered",
        "lost",
        "new_mismatch",
    )
    return {
        "n": len(items),
        **{k: sum(x[k] for x in items) for k in fields},
        "reasons": {
            name: dict(sorted(Counter(x["reason"][name] for x in items).items()))
            for name in VIEWS
        },
    }


def _layer(inputs, records, targets, initial, early):
    totals = {
        part: {"original": 0, **dict.fromkeys(VIEWS, 0)} for part in ("rs", "readings")
    }
    details = {}
    groups = {
        k: [] for k in ("all", "target", "other", "selected", "omitted", "invalid")
    }
    for key in sorted(inputs):
        doc, record = inputs[key], records[key]
        target = targets[key]
        services = defaultdict(lambda: {"rs": [], "readings": []})
        for part, counts in totals.items():
            for row, flags in zip(doc[part], record[part], strict=True):
                if early and row[0][1] > record["cut"]:
                    continue
                services[row[1]][part].append((row, flags))
                counts["original"] += 1
                for name, token in zip(VIEWS, flags, strict=True):
                    if token is not None:
                        if type(token) is not int or token < 0:
                            raise ValueError("invalid visibility code")
                        counts[name] += 1
        status = None
        if target is not None:
            services[target]  # Keep an unobserved CPU target in the denominator.
            status = (
                "invalid"
                if initial[key] is None
                else "selected"
                if target in initial[key]
                else "omitted"
            )
        found = {}
        for name, data in sorted(services.items()):
            item = _service(data["rs"], data["readings"])
            groups["all"].append(item)
            if name == target:
                groups["target"].append(item)
                groups[status].append(item)
            else:
                groups["other"].append(item)
            if data["rs"] or name == target:
                found[name] = item
        details[key] = {"target": target, "initial": status, "services": found}
    return {
        "n": len(inputs),
        "rows": totals,
        **{k: _counts(v) for k, v in groups.items()},
        "details": details,
    }


def evaluate(inputs, records, targets, initial):
    """Count report-service pairs independently at the registration and final cuts."""
    if not inputs.keys() == records.keys() == targets.keys() == initial.keys():
        raise ValueError("different report sets")
    early = _layer(inputs, records, targets, initial, True)
    full = _layer(inputs, records, targets, initial, False)
    recovered = [
        k
        for k, row in early["details"].items()
        if row["initial"] == "omitted" and row["services"][row["target"]]["recovered"]
    ]
    questions = sorted({k.rsplit("-r", 1)[0] for k in recovered})
    safe = all(
        not (layer["all"]["lost"] or layer["all"]["new_mismatch"])
        for layer in (early, full)
    )
    return {
        "early": early,
        "full": full,
        "recovered": recovered,
        "recovered_questions": questions,
        "advance": len(questions) >= 2 and safe,
    }
