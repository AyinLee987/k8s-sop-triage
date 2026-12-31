"""R400. Exact matching on the small graph of original tickets, across all arms."""

from collections import defaultdict
from functools import cache


def _match(edges, indices, examine=False):
    neighbors = defaultdict(set)
    representative = {}
    for i in indices:
        u, v = edges[i]["u"], edges[i]["v"]
        neighbors[u].add(v)
        neighbors[v].add(u)
        representative.setdefault((u, v), i)
        representative.setdefault((v, u), i)

    @cache
    def best(vertices):
        if len(vertices) < 2:
            return ()
        adj = {v: neighbors[v] & vertices for v in vertices}
        active = frozenset(v for v in vertices if adj[v])
        if active != vertices:
            return best(active)
        u = min(vertices, key=lambda v: (len(adj[v]), v))
        component = {u}
        queue = [u]
        for node in queue:
            for v in adj[node] - component:
                component.add(v)
                queue.append(v)
        if len(component) < len(vertices):
            return best(frozenset(component)) + best(vertices - component)

        # Either use one incident edge or leave u unmatched. Neighbors with
        # identical open neighborhoods are interchangeable for cardinality.
        result = ()
        tried = set()
        for v in sorted(adj[u]):
            signature = frozenset(adj[v])
            if signature in tried:
                continue
            tried.add(signature)
            candidate = (representative[u, v],) + best(vertices - {u, v})
            if len(candidate) > len(result):
                result = candidate
            if len(result) == len(vertices) // 2:
                return result
        if len(adj[u]) > 1:  # A leaf can always be matched in some maximum.
            result = max(result, best(vertices - {u}), key=len)
        return result

    tickets = frozenset(neighbors)
    initial = best(tickets)

    def witness(fixed, remaining):
        trial = fixed + best(remaining)
        if len(trial) != len(initial):
            return None
        used = {edges[i]["direction"] for i in trial}
        if len(used) >= 3:
            return trial
        # Any qualifying alternative must add a direction unseen in this
        # trial. Force one such edge and solve the remainder, at depth <= 3.
        for i in indices:
            edge = edges[i]
            if edge["direction"] in used:
                continue
            u, v = edge["u"], edge["v"]
            if u in remaining and v in remaining:
                found = witness(fixed + (i,), remaining - {u, v})
                if found is not None:
                    return found
        return None

    if examine and len(initial) >= 3:
        initial = witness((), tickets) or initial
    best.cache_clear()
    return initial


def solve(edges, examine=False):
    """Return original edge indices. The three-direction goal never reduces size."""

    def key(i):
        edge = edges[i]
        u, v = edge["u"], edge["v"]
        return (*sorted((u, v)), edge["direction"], u, edge["gain"], edge["loss"], i)

    # Parallel records need distinct representatives only for distinct directions.
    reps = {}
    for i in sorted(range(len(edges)), key=key):
        u, v, direction = key(i)[:3]
        if u != v:
            reps.setdefault((u, v, direction), i)
    indices = tuple(reps.values())
    directions = sorted({edge["direction"] for edge in edges})
    chosen = _match(edges, indices, examine and len(directions) >= 3)
    result = {"size": len(chosen), "chosen": sorted(chosen, key=key)}
    if examine:
        result["by_removal"] = {
            direction: len(
                _match(
                    edges, [i for i in indices if edges[i]["direction"] != direction]
                )
            )
            for direction in directions
        }
    return result
