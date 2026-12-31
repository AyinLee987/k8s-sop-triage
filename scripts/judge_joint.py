"""R368. Exact paired ranges over whole ballots, sharing each report within a site."""

from fractions import Fraction
from itertools import product

METRICS = ("success", "strict")


def _draws(site, arms):
    papers = sorted({p for arm in arms for p in site["take"][arm]})
    choices = []
    for paper in papers:
        a, b = site["ballots"][paper]
        # Unselected reports and identical second ballots cannot affect any contrast.
        choices.append((1,) if a == b else (1, 2))
    for indices in product(*choices):
        pick = dict(zip(papers, indices, strict=True))
        votes = {p: site["ballots"][p][i - 1] for p, i in pick.items()}
        yield pick, votes


def _values(pair, votes, metric):
    a, b = (int(votes[p][metric]) for p in pair)
    return a * b, a, b, a + b


def _diff(a, b):
    return tuple(x - y for x, y in zip(a, b, strict=True))


def _witness(events, take, pair, pick, votes):
    """Save one joint ballot choice per event. Unlisted reports may use ballot 1."""
    left, right = pair
    for i, (p, q) in enumerate(zip(take[left], take[right], strict=True), 1):
        if p == q:
            continue
        new, old = votes[p], votes[q]
        proof = {k: pick[k] for k in sorted((p, q))}
        if old["success"] and not new["success"]:
            events.setdefault(("whole", i), proof)
        if new["extra"] > old["extra"]:
            events.setdefault(("extra", i), proof)
        for j, (now, before) in enumerate(
            zip(new["credit"], old["credit"], strict=True), 1
        ):
            if before and not now:
                events.setdefault(("credit", i, j), proof)


def _bounds(vectors):
    return [(min(axis), max(axis)) for axis in zip(*vectors, strict=True)]


def _combine(ranges, *, paired=False, fractions=False):
    # The independent choices are between sites, never between arms or copies.
    cast = str if fractions else int
    limits = [
        [cast(sum(block[i][side] for block in ranges.values())) for side in (0, 1)]
        for i in range(4)
    ]
    result = {"stable": limits[0], "by_copy": limits[1:3], "total": limits[3]}
    if paired:
        result["gain"] = {
            "certain": [k for k, r in ranges.items() if r[0][0] > 0],
            "possible": [k for k, r in ranges.items() if r[0][1] > 0],
        }
        result["loss"] = {
            "certain": [k for k, r in ranges.items() if r[0][1] < 0],
            "possible": [k for k, r in ranges.items() if r[0][0] < 0],
        }
    return result


def analyze(sites, comparisons, weights=None):
    """Compare left minus right. 'possible' includes sites with a certain change."""
    if not sites:
        raise ValueError("at least one site is required")
    arms = sorted(next(iter(sites.values()))["take"])
    pairs = {f"{a}_{b}": (a, b) for a, b in sorted(comparisons)}
    if weights and (
        weights.keys() != sites.keys() or not {"C", "T", "keep"} <= set(arms)
    ):
        raise ValueError("matched comparison requires C, T, keep and a weight per site")
    losses = {name: {"whole": [], "credit": [], "extra": []} for name in pairs}
    ranges = {m: {} for m in METRICS}
    for key, site in sorted(sites.items()):
        take = site["take"]
        if sorted(take) != arms or any(len(v) != 2 for v in take.values()):
            raise ValueError("each site needs the same arms with two selections each")
        if weights:
            weight = weights[key]
            if not isinstance(weight, (Fraction, int)) or not 0 <= weight <= 1:
                raise ValueError("expected an exact selection probability")
        witnesses = {name: {} for name in pairs}
        local = {
            m: {("group", a): [] for a in arms} | {("pair", p): [] for p in pairs}
            for m in METRICS
        }
        for pick, votes in _draws(site, arms):
            for name, pair in pairs.items():
                _witness(witnesses[name], take, pair, pick, votes)
            for metric, buckets in local.items():
                scores = {a: _values(take[a], votes, metric) for a in arms}
                for arm, vector in scores.items():
                    buckets["group", arm].append(vector)
                for name, (a, b) in pairs.items():
                    buckets["pair", name].append(_diff(scores[a], scores[b]))
                if weights:
                    c = _diff(scores["C"], scores["keep"])
                    t = _diff(scores["T"], scores["keep"])
                    buckets.setdefault(("matched", ""), []).append(
                        _diff(c, [weight * x for x in t])
                    )
        for name, events in witnesses.items():
            for (kind, *indices), proof in sorted(events.items()):
                losses[name][kind].append([key, *indices, proof])
        for metric, buckets in local.items():
            for tag, vectors in buckets.items():
                ranges[metric].setdefault(tag, {})[key] = _bounds(vectors)
    return {
        **{
            metric: {
                "groups": {a: _combine(table["group", a]) for a in arms},
                "comparisons": {
                    p: _combine(table["pair", p], paired=True) for p in pairs
                },
                "matched": _combine(table["matched", ""], fractions=True)
                if weights
                else None,
            }
            for metric, table in ranges.items()
        },
        "losses": losses,
    }
