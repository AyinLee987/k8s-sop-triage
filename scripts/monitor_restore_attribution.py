"""R224 exact attribution over a frozen two-read action space. Offline, no inference."""

from __future__ import annotations

from collections import Counter
from itertools import pairwise, product, zip_longest
from pathlib import Path
from tempfile import TemporaryDirectory

from scripts import monitor_restore_transfer as transfer

score = transfer.score
trial = score.trial
h, require = trial.h, trial.require
DOC = trial.ROOT / "MONITOR_RESTORE_STEPS.json"
DIGEST = "fe6ed17b2e373786960ad33e3d5a4cd765d6ac7dad962903576c0c3b62585c08"


def mask(path):
    return score.mask_of(i - 1 for i in path)


def effects(case, path):
    return case["states"][mask(path)]


def loss(case, path):
    return score.miss(effects(case, path), case["states"][-1])


def options(case, prefix):
    # Stopping is allowed after every reply. Repeats consume a slot.
    ids = range(1, len(case["pages"]) + 1)
    require(len(prefix) <= 2 and all(type(i) is int and i in ids for i in prefix))
    for n in range(3 - len(prefix)):
        for suffix in product(ids, repeat=n):
            yield prefix + suffix


def best_loss(case, prefix):
    return min(loss(case, p) for p in options(case, prefix))


def changed_calls(a, b):
    return sum(i != j for i, j in zip_longest(a, b))


def repair(case, path, step, base):
    require(0 < step <= len(path) + 1)
    candidates = [p for p in options(case, path[: step - 1]) if loss(case, p) == base]

    def key(p):
        return changed_calls(p, path), score.cost(case, mask(p)), len(p), p

    return min(candidates, key=key)


def attribute(case, path):
    path = tuple(path)
    states = [effects(case, path[:i]) for i in range(len(path) + 1)]
    achievable = [best_loss(case, path[:i]) for i in range(len(path) + 1)]
    final = loss(case, path)
    # Appending the decision to stop keeps a premature submission observable.
    distances = achievable + [final]
    require(all(a <= b for a, b in pairwise(distances)))
    require(
        distances[0]
        == score.miss(case["states"][score.best(case, 2)], case["states"][-1])
    )
    first = next((i for i, v in enumerate(distances) if v > distances[0]), None)
    base = distances[0]
    ref = case["states"][-1]
    silent = [i for i in range(1, len(states)) if states[i][1:] == states[i - 1][1:]]
    extra = [i for i in range(1, len(states)) if states[i - 1][1:] == ref[1:]]
    replacement = repair(case, path, first, base) if first else None
    if replacement is not None:
        require(path[: first - 1] == replacement[: first - 1] and path != replacement)
        require(loss(case, replacement) == base < final)

    def calls(ids):
        return [case["pages"][j - 1][0] for j in ids]

    return {
        "issued": calls(path),
        "bounds": [v[1:] for v in states],
        "minimum": distances,
        "silent": silent,
        "already": extra,
        "blocked": bool(base),
        "lost": first if not base else None,
        "partial": first if base else None,
        "at_stop": bool(first and first > len(path)),
        "substitute": calls(replacement) if replacement is not None else None,
        "corrected": effects(case, replacement)[1:]
        if replacement is not None
        else None,
    }


def replay(case, packet, arm, issued):
    """Exercise the original stateful protocol in a fresh ledger for every path."""
    positions = {p[0]: j for j, p in enumerate(case["pages"], 1)}
    path = tuple(positions[i] for i in issued)
    module = trial.reader.protocol()
    with TemporaryDirectory() as where:
        ledger = Path(where)
        for n, number in enumerate(path, 1):
            req = {
                "id": n,
                "method": "tools/call",
                "params": {"name": "receipt", "arguments": {"issued": number}},
            }
            result = module.respond(req, ledger, packet["replies"])["result"]
            row = effects(case, path[:n])
            expected = dict(
                zip(("verified", "count_min", "rank_min"), row, strict=True)
            )
            if arm == "G":
                expected["same"] = row[1:] == case["states"][-1][1:]
            text = h.encode(expected)
            require(
                result
                == {"content": [{"type": "text", "text": text}], "isError": False}
            )
            require(
                h.get(ledger / f"{n}.json")
                == {"issued": number, "text": text, "ok": True}
            )
        require(len(list(ledger.iterdir())) == len(path))
    return effects(case, path)


def cohort(table, roster, records):
    cases = table.archive()
    jobs, packets, sign = table.prepare()
    require(sign == table.LOCK and jobs.keys() == records.keys())
    for key, (name, arm) in jobs.items():
        case = cases[name]
        obs = records[key]
        reads = obs["calls"]
        require(
            not obs["issue"]
            and all(c["ok"] and c["attempt"] == i + 1 for i, c in enumerate(reads))
        )
        require(all(a["end"] < b["batch"] for a, b in pairwise(reads)))
        path = tuple(c["issued"] for c in reads)
        require(score.picked(case, obs) == mask(path))
        entry = attribute(case, path)
        current = replay(case, packets[key], arm, entry["issued"])
        entry["supported"] = obs["answer"] == [*current, max(current[1:]) > 0]
        if entry["substitute"] is not None:
            fixed = replay(case, packets[key], arm, entry["substitute"])
            require(fixed[1:] == entry["corrected"])
        tag = "extended" if case.get("extended") else roster
        yield [tag, name, arm, entry]


def audit():
    result = []
    for source, score_file, tag in [
        (trial, score, "formal"),
        (transfer, transfer, "pilot"),
    ]:
        rows = h.get(score_file.DOC)
        require(h.digest(rows) == score_file.DIGEST)
        result.extend(cohort(source, tag, rows))
    require(len(result) == 84)
    return result


def summarize(rows):
    groups = {}
    for tag, case, arm, rec in rows:
        for name in (tag, arm, "total"):
            c = groups.setdefault(name, Counter())
            n = len(rec["issued"])
            opportunity = rec["lost"] or rec["partial"]
            c.update(
                sessions=1,
                readers=int(n > 0),
                reads=n,
                blocked=int(rec["blocked"]),
                exact_lost=int(bool(rec["lost"])),
                partial_lost=int(bool(rec["partial"])),
                flat_calls=len(rec["silent"]),
                after_satisfied=len(rec["already"]),
                flat_sessions=int(bool(rec["silent"])),
                misreported=int(not rec["supported"]),
                flat_blocked=sum(int(rec["blocked"]) for _ in rec["silent"]),
                flat_then_success=sum(
                    not rec["blocked"] and not rec["lost"] and i not in rec["already"]
                    for i in rec["silent"]
                ),
                flat_at_loss=int(rec["lost"] in rec["silent"]),
                first_flat_hit=int(
                    bool(rec["silent"]) and rec["lost"] == rec["silent"][0]
                ),
                last_hit=int(bool(n) and rec["lost"] == n),
                last_opportunity_hit=int(bool(n) and opportunity == n),
                first_flat_opportunity_hit=int(
                    bool(rec["silent"]) and opportunity == rec["silent"][0]
                ),
            )
    return groups


if __name__ == "__main__":
    rows = h.get(DOC)
    require(h.digest(rows) == DIGEST and h.digest(audit()) == DIGEST)
    print(h.encode(summarize(rows)))
