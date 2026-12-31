"""R344. Score service sets and preserve report-object identities across repeats."""

ARMS = ("A", "B", "C")
RUNS = tuple(a + i for a in ARMS for i in ("1", "2"))
SLICES = {"FL03-r1": "cartservice", "FL04-r1": "recommendationservice"}


def _question(name):
    return name.rsplit("-r", 1)[0]


def _selection(value):
    if value is None:
        return None
    if (
        not isinstance(value, list)
        or any(not isinstance(x, str) or not x.strip() for x in value)
        or len(set(value)) != len(value)
    ):
        raise ValueError("expected a list of distinct services")
    return frozenset(value)


def _items(pairs):
    return [list(item) for item in sorted(pairs)]


def _summary(replies, truth, prior=None):
    """Each report has one or two attempts. Stable events must occur in every attempt."""
    exact, invalid, empty, disagree = [], [], [], []
    extra, missed, secondary, cleared = set(), set(), set(), set()
    primary = 0
    for k in sorted(truth):
        group = replies[k]
        if None in group:
            invalid.append(k)
            continue
        if not all(group):
            empty.append(k)
        if len(set(group)) > 1:
            disagree.append(k)
        seen = frozenset.union(*group)
        common = frozenset.intersection(*group)
        target = set(truth[k])
        if common == seen == target:
            exact.append(k)
        primary += truth[k][0] in common
        secondary.update((k, svc) for svc in truth[k][1:] if svc in common)
        extra.update((k, svc) for svc in common - target)
        missed.update((k, svc) for svc in target - seen)
        if prior is not None and prior[k] and all(group):
            cleared.update((k, svc) for svc in prior[k] - target - seen)

    result = {
        "n": len(truth),
        "questions": len({_question(k) for k in truth}),
        "primary": primary,
        "secondary_total": sum(len(t) - 1 for t in truth.values()),
        "extra_questions": sorted({_question(k) for k, _ in extra}),
    }
    for field, keys in (
        ("exact", exact),
        ("invalid", invalid),
        ("empty", empty),
        ("disagree", disagree),
    ):
        result[field] = len(keys)
        result[field + "_cases"] = keys
    events = {"extra": extra, "missed": missed, "secondary": secondary}
    if prior is not None:
        events.update(
            persistent={(k, s) for k, s in extra if prior[k] and s in prior[k]},
            new={
                (k, s) for k, s in extra if prior[k] is not None and s not in prior[k]
            },
            cleared=cleared,
        )
    for field, pairs in events.items():
        result[field] = len(pairs)
        result[field + "_items"] = _items(pairs)
    return result


def early(initial, truth):
    """Only distinct questions with a named early extra open the final phase."""
    if initial.keys() != truth.keys() or not all(_selection(x) for x in truth.values()):
        raise ValueError("expected matching reports and nonempty target lists")
    result = _summary({k: (_selection(v),) for k, v in initial.items()}, truth)
    result["advance"] = len(result["extra_questions"]) >= 2
    return result


def _compare(base, shown, truth):
    unpaired = set(base["invalid_cases"]) | set(shown["invalid_cases"])
    before, after = set(base["exact_cases"]), set(shown["exact_cases"])
    gain, loss = after - before - unpaired, before - after - unpaired
    net = len(gain) - len(loss)
    by_question = {}
    for k in sorted(truth):
        q = _question(k)
        by_question[q] = by_question.get(q, 0) + (k in gain) - (k in loss)
    improved = [q for q, v in by_question.items() if v > 0]

    def added(right, left, field):
        old = set(map(tuple, left[field]))
        return [
            obj
            for obj in right[field]
            if obj[0] not in unpaired and tuple(obj) not in old
        ]

    extra = added(shown, base, "extra_items")
    lost = added(base, shown, "secondary_items")
    return {
        "gain": len(gain),
        "loss": len(loss),
        "net": net,
        "gain_cases": sorted(gain),
        "loss_cases": sorted(loss),
        "unpaired": sorted(unpaired),
        "by_question": by_question,
        "improved": improved,
        "added_extra": extra,
        "lost_secondary": lost,
        "passed": net > 0 and len(improved) >= 2 and not (extra or lost or unpaired),
    }


def _presence(answer, service):
    if answer is None:
        return "invalid"
    if not answer:
        return "empty"
    return "named" if service in answer else "absent"


def evaluate(initial, final, truth):
    """Compare intact pairs. An invalid answer blocks advancement, including at intake."""
    start = early(initial, truth)
    if final.keys() != truth.keys() or any(
        row.keys() != set(RUNS) for row in final.values()
    ):
        raise ValueError("expected six final slots for every report")
    prior = {k: _selection(v) for k, v in initial.items()}
    replies = {r: {k: _selection(v[r]) for k, v in final.items()} for r in RUNS}
    runs = {
        r: _summary({k: (x,) for k, x in data.items()}, truth, prior)
        for r, data in replies.items()
    }
    arms = {
        a: _summary(
            {k: (replies[a + "1"][k], replies[a + "2"][k]) for k in truth}, truth, prior
        )
        for a in ARMS
    }
    vs = {a: _compare(arms[a], arms["B"], truth) for a in ("A", "C")}
    complete = not start["invalid"] and not any(row["invalid"] for row in arms.values())
    slices = {
        k: {
            "service": svc,
            "initial": _presence(prior[k], svc),
            **{r: _presence(replies[r][k], svc) for r in RUNS},
        }
        for k, svc in SLICES.items()
        if k in truth
    }
    return {
        "early": start,
        "runs": runs,
        "arms": arms,
        "vs": vs,
        "slices": slices,
        "complete": complete,
        "advance": start["advance"]
        and complete
        and all(x["passed"] for x in vs.values()),
    }
