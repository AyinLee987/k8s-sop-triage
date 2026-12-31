"""R420. Joint client waits on the same request vs within-block shuffled matches."""

from collections import defaultdict
from random import Random

from scripts import query_path as p

h, need = p.h, p.need
DOC = p.DOC.with_name("QUERY_JOINT.json")
DIGEST = "185da221340ff54cec8ea97242494c315285adc525a88d2f2da4adcd0d2dda66"
SEED = 202701420
LIMIT = 100_000
WIDTH = 5 * p.SECOND
REPEATS = 199


def tally(rows):
    """Lower and upper counts from observed queries and uncertain outside time."""
    within = set()
    slow = set()
    possible = set()
    both = set()
    maybe = set()
    all_ids = set()
    for key, q, outer in rows:
        all_ids.add(key)
        if q:
            within.add(key)
        if outer is not False:
            possible.add(key)
            if q:
                maybe.add(key)
        if outer:
            slow.add(key)
            if q:
                both.add(key)
    return {
        "n": len(all_ids),
        "query": len(within),
        "outer": [len(slow), len(possible)],
        "both": [len(both), len(maybe)],
    }


def permutation(keys, queries, waits, pools, seed):
    # Within a block, shuffling the threshold indicators induces the same
    # distribution as shuffling the raw durations and applying a fixed threshold.
    rng = Random(seed)
    changed = set()
    mixed = []
    fixed = set()
    for bucket in pools:
        bits = [waits[i] for i in bucket]
        if any(bits) and not all(bits):
            mixed.append((bucket, bits))
        elif bits[0]:
            fixed.update(keys[i] for i in bucket if queries[i])
    counts = []
    for _ in range(REPEATS):
        present = fixed.copy()
        for bucket, bits in mixed:
            order = bits.copy()
            rng.shuffle(order)
            for i, slow in zip(bucket, order, strict=True):
                if waits[i] != slow:
                    changed.add(keys[i])
                if slow and queries[i]:
                    present.add(keys[i])
        counts.append(len(present))
    return {
        "blocks": len(pools),
        "exchangeable": len(mixed),
        "changed": len(changed),
        "both": counts,
    }


def evaluate(rows, seed):
    pools = defaultdict(list)
    keys = []
    queries = []
    waits = []
    for i, row in enumerate(rows):
        keys.append(row["trace"])
        queries.append(row["query"] >= LIMIT)
        d = row["difference"]
        waits.append(None if d is None else d >= LIMIT)
        if d is not None:
            need(d >= 0 and row["caller"])
            pools[(row["finish"] // WIDTH, row["caller"])].append(i)
    return {
        "traces": tally(zip(keys, queries, waits, strict=True)),
        "requests": tally(zip(range(len(rows)), queries, waits, strict=True)),
        "shuffle": permutation(
            keys, queries, waits, [pools[k] for k in sorted(pools)], seed
        ),
    }


def verify_roster(data, old):
    need(
        data["source"] == p.DIGEST
        and data["seed"] == SEED
        and data["threshold_us"] == LIMIT
        and data["block_us"] == WIDTH
        and data["repeats"] == REPEATS
        and old["advance"]
    )
    need(set(data["cases"]) == {k for k, v in old["cases"].items() if v["ready"]})
    for k, pair in data["cases"].items():
        for window, base in zip(pair, old["cases"][k]["windows"], strict=True):
            selected = base["selected"]
            for v in ("requests", "traces"):
                need(window[v]["n"] == selected[v])
            req = window["requests"]
            need(
                req["outer"][1] - req["outer"][0]
                == req["n"] - selected["outer"].get("paired", 0)
            )
    return data


def collect(progress=None):
    old = p.verified()
    cases = {}

    def observe(k, pair):
        if old["cases"][k]["ready"]:
            cases[k] = [
                evaluate(rows, f"{SEED}/{k}/{w}") for w, rows in enumerate(pair)
            ]

    need(p.collect(progress, observe) == old)
    return verify_roster(
        {
            "source": p.DIGEST,
            "seed": SEED,
            "threshold_us": LIMIT,
            "block_us": WIDTH,
            "repeats": REPEATS,
            "cases": cases,
        },
        old,
    )


def verified():
    data = h.get(DOC)
    need(h.digest(data) == DIGEST)
    return verify_roster(data, p.verified())
