"""R352. Compare service sets at the same handoff, without assigning mechanisms."""

ARMS = ("A", "B", "C")
RUNS = tuple(a + i for a in ARMS for i in ("1", "2"))
CONTROLS = {
    "A_plus_B": ("A", "failed"),
    "A_plus_C": ("A", "slow"),
    "B_plus_C": ("B", "slow"),
}


def _services(values):
    if not isinstance(values, list) or any(
        not isinstance(v, str) or not v.strip() for v in values
    ):
        raise ValueError("expected service names")
    return frozenset(values)


def _answers(picks, rules):
    result = {a: {} for a in (*ARMS, *CONTROLS)}
    for k, row in picks.items():
        if row.keys() != set(RUNS):
            raise ValueError("expected six slots, including invalid answers")
        for a in ARMS:
            result[a][k] = tuple(
                None if row[a + i] is None else _services(row[a + i])
                for i in ("1", "2")
            )
        for name, (arm, rule) in CONTROLS.items():
            extra = _services(rules[k][rule])
            if len(extra) != 1:
                extra = frozenset()
            result[name][k] = tuple(
                None if x is None else x | extra for x in result[arm][k]
            )
    return result


def _counts(keys, responses, truths, indices):
    """A stable hit or extra is present twice. A stable omission is absent twice."""
    exact, invalid, empty, disagree = [], [], [], []
    missed, extra, cpu = [], [], []
    for k in keys:
        chosen = [responses[k][i] for i in indices]
        if None in chosen:
            invalid.append(k)
            continue
        if not all(chosen):
            empty.append(k)
        if len(set(chosen)) > 1:
            disagree.append(k)
        common, seen = frozenset.intersection(*chosen), frozenset.union(*chosen)
        target = truths[k]
        if common == seen == target.keys():
            exact.append(k)
        missed.extend([k, s] for s in sorted(target.keys() - seen))
        extra.extend([k, s] for s in sorted(common - target.keys()))
        cpu.extend([k, s] for s in sorted(common) if target.get(s) == "cpu")
    return {
        "exact": len(exact),
        "exact_cases": exact,
        "invalid": len(invalid),
        "invalid_cases": invalid,
        "empty": len(empty),
        "empty_cases": empty,
        "disagree": len(disagree),
        "disagree_cases": disagree,
        "cpu_hits": len(cpu),
        "cpu_items": cpu,
        "missed": len(missed),
        "missed_items": missed,
        "extra": len(extra),
        "extra_items": extra,
    }


def _single(keys, left, right, truths, index):
    gained, lost, added, removed, unpaired = [], [], [], [], []
    for k in keys:
        x, y = left[k][index], right[k][index]
        if x is None or y is None:
            unpaired.append(k)
            continue
        true = truths[k].keys()
        gained.extend([k, s] for s in sorted((y - x) & true))
        lost.extend([k, s] for s in sorted((x - y) & true))
        added.extend([k, s] for s in sorted(y - x - true))
        removed.extend([k, s] for s in sorted(x - y - true))
    return {
        "gained": gained,
        "lost": lost,
        "added_extra": added,
        "removed_extra": removed,
        "lost_cpu": [[k, s] for k, s in lost if truths[k][s] == "cpu"],
        "unpaired": unpaired,
    }


def _compare(keys, answers, arms, truths, name):
    base, c = arms[name], arms["C"]
    invalid = set(base["invalid_cases"] + c["invalid_cases"])
    before, after = set(base["exact_cases"]), set(c["exact_cases"])
    gain, loss = sorted(after - before - invalid), sorted(before - after - invalid)
    recovered = [[k, s] for k, s in base["missed_items"] if k in gain]
    return {
        "gain": len(gain),
        "loss": len(loss),
        "net": len(gain) - len(loss),
        "gain_cases": gain,
        "loss_cases": loss,
        "unpaired": sorted(invalid),
        "recovered_items": recovered,
        "recovered_cases": sorted({k for k, _ in recovered}),
        "runs": {
            str(i + 1): _single(keys, answers[name], answers["C"], truths, i)
            for i in (0, 1)
        },
    }


def _layer(keys, answers, truths):
    keys = sorted(keys)
    arms = {
        name: {
            **_counts(keys, group, truths, (0, 1)),
            "runs": {str(i + 1): _counts(keys, group, truths, (i,)) for i in (0, 1)},
        }
        for name, group in answers.items()
    }
    vs = {a: _compare(keys, answers, arms, truths, a) for a in arms if a != "C"}
    b = vs["B"]
    gates = {
        "complete": not any(arms[a]["invalid"] for a in ARMS),
        "two_cases": len(b["recovered_cases"]) >= 2,
        "above_controls": all(vs[a]["net"] > 0 for a in CONTROLS),
        "no_regression": not b["loss"],
        "no_added_extra": not any(v["added_extra"] for v in b["runs"].values()),
        "no_lost_true": not any(v["lost"] for v in b["runs"].values()),
    }
    return {
        "n": len(keys),
        "cpu_total": sum(v == "cpu" for k in keys for v in truths[k].values()),
        "arms": arms,
        "vs": vs,
        "gates": gates,
        "passed": all(gates.values()),
    }


def evaluate(picks, truths, rules):
    """C versus each comparator. Eligibility for double-fault claims is external."""
    if not picks.keys() == truths.keys() == rules.keys() or not all(truths.values()):
        raise ValueError("different case sets or missing labels")
    answers = _answers(picks, rules)
    network = {k for k, t in truths.items() if "network" in t.values()}
    groups = {
        "all": truths.keys(),
        "network": network,
        "no_network": truths.keys() - network,
        "single": {k for k, t in truths.items() if len(t) == 1},
        "double": {k for k, t in truths.items() if len(t) == 2},
        "cpu": {k for k, t in truths.items() if "cpu" in t.values()},
    }
    layers = {name: _layer(keys, answers, truths) for name, keys in groups.items()}
    return {
        **layers,
        "complete": layers["all"]["gates"]["complete"],
        "advance": layers["all"]["passed"],
    }
