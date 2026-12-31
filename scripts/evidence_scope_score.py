"""R361. Compare citation reminders without assigning evidence to omitted services."""

from collections import defaultdict
from fractions import Fraction


def _expect(n, wrong, draws):
    return Fraction(wrong * draws, n) if n else Fraction()


def _summary(groups, deduplicate):
    result = {}
    for label in ("none", "all", "U", "V", "added", "cross"):
        items = groups[label]
        # A citation checked once may still affect multiple responses.
        rows = len({row for _, row, _ in items})
        counts = (
            {key: wrong for key, _, wrong in items}.values()
            if deduplicate
            else [wrong for _, _, wrong in items]
        )
        wrong = sum(counts)
        result[label] = {
            "n": len(counts),
            "wrong": wrong,
            "right": len(counts) - wrong,
            "rows": rows,
            "wrong_cases": sorted({key[0] for key, _, bad in items if bad}),
        }
    total, v = result["all"], result["V"]
    result["random"] = float(_expect(total["n"], total["wrong"], v["n"]))
    return result


def _score(records, truth):
    groups, strata = defaultdict(list), defaultdict(list)
    seen = {}
    invalid = empty = missed = missing_rows = targets = 0
    for row, record in enumerate(records):
        case, picks = record["case"], record["picks"]
        if picks is None:
            invalid += 1
            continue
        expected = set(truth[case])
        missing = expected - {p["name"] for p in picks}
        empty += not picks
        targets += len(expected)
        missed += len(missing)
        missing_rows += bool(missing)
        for pick in picks:
            key = (case, pick["name"], pick["digest"])
            wrong = pick["name"] not in expected
            u, side, cross = (
                not pick["named"],
                pick["sidecar"],
                pick.get("cross", False),
            )
            if seen.setdefault(key, (u, side, cross)) != (u, side, cross):
                raise ValueError("inconsistent visibility for the same citation")
            v = u or side
            strata[case, record["material"]].append((wrong, u, v))
            for label, match in (
                ("all", True),
                ("U", u),
                ("V", v),
                ("added", v and not u),
                ("cross", cross),
            ):
                if match:
                    groups[label].append((key, row, wrong))

    unique = _summary(groups, True)
    occurrences = _summary(groups, False)
    matched = u_first = Fraction()
    for items in strata.values():
        n = len(items)
        wrong = sum(bad for bad, _, _ in items)
        k = sum(v for _, _, v in items)
        fixed = [bad for bad, u, _ in items if u]
        matched += _expect(n, wrong, k)
        u_first += sum(fixed) + _expect(
            n - len(fixed), wrong - sum(fixed), k - len(fixed)
        )
    occurrences.update(matched=float(matched), u_first=float(u_first))

    total, v, added = unique["all"], unique["V"], unique["added"]
    hits = occurrences["V"]["wrong"]
    return {
        "cases": len({r["case"] for r in records}),
        "rows": len(records),
        "invalid": invalid,
        "empty": empty,
        "targets": targets,
        "missed": missed,
        "missing_rows": missing_rows,
        "unique": unique,
        "occurrences": occurrences,
        "checks": {
            "two_cases": len(v["wrong_cases"]) >= 2,
            "enriched": v["wrong"] * total["n"] > total["wrong"] * v["n"],
            "new_wrong": added["wrong"] > 0,
            "no_new_right": added["right"] == 0,
            "beats_matched": hits > matched,
            "beats_u_first": hits > u_first,
        },
    }


def evaluate(records, truth):
    """Count omissions only on valid responses. Gate on the non-discovery cases."""
    primary = _score([r for r in records if r["case"] != "FL09"], truth)
    return {
        "primary": primary,
        "example": _score([r for r in records if r["case"] == "FL09"], truth),
        "all": _score(records, truth),
        "advance": all(primary["checks"].values()),
    }
