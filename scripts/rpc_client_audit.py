"""Audit suspected caller mismatches separately from the two extractions."""

import random

from scripts import rpc_client_screen as s

GROUPS = "ABC"


def conditional(edge):
    client, method = edge
    return method not in s.CLIENTS[client]


def candidates(papers):
    return {
        k: sorted(edge for edge in s.baseline(t) if conditional(edge))
        for k, t in papers.items()
    }


def balanced(papers):
    selected = candidates(papers)
    work = [k for k in sorted(papers) if selected[k]]
    random.Random(s.SEED).shuffle(work)
    work.sort(key=lambda k: -len(papers[k]))
    return {
        g: {f"{i + 1:02}": k for i, k in enumerate(work[j::3])}
        for j, g in enumerate(GROUPS)
    }


def rule_packet(papers, group):
    selected = candidates(papers)
    return [
        {"id": i, "candidates": [".".join(e) for e in selected[k]], "text": papers[k]}
        for i, k in balanced(papers)[group].items()
    ]


def pack(base, papers):
    for group in GROUPS:
        path = base / "rules" / group
        path.mkdir(parents=True)
        s.h.put(path / "papers.json", rule_packet(papers, group))


def read_rule(base, papers, group):
    folder = base / "rules" / group
    if s.h.get(folder / "papers.json") != rule_packet(papers, group):
        raise ValueError("modified audit packet")
    keys = balanced(papers)[group]
    rows = s.h.get(folder / "findings.json")
    required = {
        (item["id"], edge)
        for item in rule_packet(papers, group)
        for edge in item["candidates"]
    }
    results = {}
    for row in rows:
        key = row["id"], row["edge"]
        if key not in required:
            raise ValueError("unexpected candidate")
        required.remove(key)
        case = keys[key[0]]
        client, method = key[1].split(".")
        q = row["quote"]
        if (
            row["verdict"] not in {"assert", "ambiguous", "absent"}
            or type(row["dispatch"]) is not bool
            or not isinstance(q, str)
            or q not in papers[case]
            or (row["verdict"] != "absent" and not s.OPS[method].search(q))
            or (row["dispatch"] and row["verdict"] != "assert")
        ):
            raise ValueError("invalid citation")
        results[case, (client, method)] = row
    if required:
        raise ValueError("incomplete review")
    return results


FIELDS = ("event", "tokens", "cached", "output", "seconds", "invalid", "hits")
HEAD = (
    "run",
    "author",
    "methods",
    "rule",
    *(f"{r}_{name}" for r in "ab" for name in FIELDS),
    "joint",
    "review_negative",
)
FLAGS = (
    "run",
    "author",
    "client",
    "method",
    "rule",
    "a",
    "b",
    "rule_verdict",
    "rule_action",
    "verdict",
    "dispatch",
)
STATES = {"assert", "absent", "ambiguous"}


def label(edges):
    return "|".join(".".join(e) for e in sorted(edges))


def hits(result):
    return set(result["hits"]) if result else set()


def disputes(papers, results):
    for k, t in sorted(papers.items()):
        edges = s.baseline(t) | hits(results[k, "a"]) | hits(results[k, "b"])
        for edge in sorted(edges):
            if conditional(edge):
                yield k, edge


def negative(papers, results):
    keys = [
        k
        for k, t in sorted(papers.items())
        if not s.baseline(t)
        and all(results[k, r] and not hits(results[k, r]) for r in "ab")
    ]
    random.Random(s.SEED).shuffle(keys)
    return keys[:3]


def screened(papers, results):
    if set(results) != {(k, r) for k in papers for r in "ab"}:
        raise ValueError("incomplete cohort")
    events = [v["event"] for v in results.values() if v]
    if len(set(events)) != len(events):
        raise ValueError("duplicate reader event")
    review = negative(papers, results)
    yield HEAD
    for key, text in sorted(papers.items()):
        prefix = (*key, "|".join(sorted(s.methods(text))), label(s.baseline(text)))
        details = []
        for reader in "ab":
            result = results[key, reader]
            details.extend(
                [result[f] for f in FIELDS[:-1]] + [label(hits(result))]
                if result
                else [""] * len(FIELDS)
            )
        same = hits(results[key, "a"]) & hits(results[key, "b"])
        yield (*prefix, *details, label(same), int(key in review))


def conclusions(papers, results, rules, decisions):
    expected = {(k, e) for k, edges in candidates(papers).items() for e in edges}
    if set(rules) != expected or set(decisions) != set(disputes(papers, results)):
        raise ValueError("missing conflict reviews")
    yield FLAGS
    for key, edge in disputes(papers, results):
        probe = rules.get((key, edge))
        final, action = decisions[key, edge]
        if (
            final not in STATES
            or type(action) is not bool
            or (action and final != "assert")
        ):
            raise ValueError("invalid final review")
        yield (
            *key,
            *edge,
            int(bool(probe)),
            *(int(edge in hits(results[key, r])) for r in "ab"),
            probe["verdict"] if probe else "",
            int(probe["dispatch"]) if probe else "",
            final,
            int(action),
        )


def line_breaks(root, papers, results):
    """Post hoc sensitivity only. Preserve the exact-match comparison."""
    extra = {}
    for n, (k, r) in s.schedule(papers).items():
        result = results[k, r]
        if not result:
            raise ValueError("missing session")
        raw = (root / n / "events.jsonl").read_bytes()
        if s.hashlib.sha256(raw).hexdigest() != result["event"]:
            raise ValueError("changed event")
        rows = s.h.decode(raw, root / n, False)["result"]["edges"]
        flat = [dict(v, quote=v["quote"].replace("\r\n", "\n")) for v in rows]
        parsed, bad = s.extract(papers[k].replace("\r\n", "\n"), {"edges": flat})
        recovered = set(parsed) - hits(result)
        if bad + len(recovered) != result["invalid"]:
            raise ValueError("recheck normalized citations")
        extra[k, r] = recovered
    return extra
