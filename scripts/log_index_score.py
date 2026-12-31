"""R358. Score the selected service separately from the kind of citation."""

TARGET = "currencyservice"
FIRST = ("FR", "FZ", "DR", "DZ")
SECOND = ("IR", "IZ", "MR", "MZ")
MASKED = {"I": 13, "M": 8}


def _arm(name, votes):
    runs = {
        k: []
        for k in (
            "exact",
            "empty",
            "invalid",
            "extra",
            "zero",
            "index_only",
            "exact_zero",
        )
    }
    items = {k: [] for k in ("extra", "zero", "index_only")}
    for i in range(1, 5):
        key = name + str(i)
        choice = votes[key]
        if choice is None:
            runs["invalid"].append(key)
            continue
        if not isinstance(choice, dict):
            raise TypeError("expected a service-to-request mapping")
        if not choice:
            runs["empty"].append(key)
        if choice.keys() == {TARGET}:
            runs["exact"].append(key)
            if choice[TARGET] == 0:
                runs["exact_zero"].append(key)
        for service, request in sorted(choice.items()):
            if (
                not isinstance(service, str)
                or not service.strip()
                or type(request) is not int
                or request < 0
                or (request == 0 and name[1] == "R")
            ):
                raise ValueError("invalid service or request number")
            if service != TARGET:
                items["extra"].append([key, service])
            if request == 0:
                items["zero"].append([key, service])
            if request == MASKED.get(name[0]):
                items["index_only"].append([key, service])
    for field, entries in items.items():
        runs[field] = sorted({key for key, _ in entries})
    return {
        **{k: len(v) for k, v in runs.items()},
        **{k + "_runs": v for k, v in runs.items()},
        **{k + "_items": v for k, v in items.items()},
    }


def evaluate(votes):
    """Use four attempts per arm. The second phase cannot revise first-phase results."""
    full = len(votes) == 32
    names = FIRST + SECOND if full else FIRST
    if votes.keys() != {a + str(i) for a in names for i in range(1, 5)}:
        raise ValueError("expected complete stage slots, with None for invalid answers")
    arms = {name: _arm(name, votes) for name in names}
    exact = {k: v["exact"] for k, v in arms.items()}
    delta = {
        mode: {
            "F_D": exact["F" + mode] - exact["D" + mode],
            "I_D": exact["I" + mode] - exact["D" + mode] if full else None,
            "M_I": exact["M" + mode] - exact["I" + mode] if full else None,
        }
        for mode in ("R", "Z")
    }
    delta["D_gain"] = exact["DZ"] - exact["DR"]
    delta["shrink"] = delta["R"]["F_D"] - delta["Z"]["F_D"]
    complete = not any(arms[k]["invalid"] for k in FIRST)
    proceed = complete and exact["FR"] >= 3 and exact["DR"] <= 1
    multi = (
        complete
        and min(exact["FR"], exact["FZ"]) >= 3
        and delta["D_gain"] >= 2
        and delta["shrink"] >= 2
        and arms["DZ"]["exact_zero"] >= 2
    )
    eligible = proceed and full and not any(arms[k]["invalid"] for k in SECOND)
    index = eligible and all(
        delta[m]["I_D"] >= 2 and exact["M" + m] >= 3 for m in ("R", "Z")
    )
    body = eligible and all(
        delta[m]["M_I"] >= 2 and exact["M" + m] >= 3 and exact["F" + m] >= 3
        for m in ("R", "Z")
    )
    # Both thresholds can hold for M=4, I=2 and D=0. Only test body interaction then.
    return {
        "proceed": proceed,
        "multi": multi,
        "index": index and not body,
        "index_signal": index,
        "body": body,
        "arms": arms,
        "delta": delta,
    }
