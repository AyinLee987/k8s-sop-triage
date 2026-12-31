"""R334. Suggest a service to inspect, without assigning fault."""


def suggest(slow, stable):
    """Use distinct cross-service neighbors, independent of RPC direction."""
    pairs = {frozenset((a, b)) for a, b in slow if a != b}
    if not pairs:
        return {"service": None, "basis": "no_slow_pair"}

    if len(pairs) > 1:
        common = frozenset.intersection(*pairs)
        if len(common) == 1:
            return {"service": next(iter(common)), "basis": "shared"}
        return {"service": None, "basis": "conflict"}

    # A stable operation between the same two endpoints adds no other neighbor.
    pair = next(iter(pairs))
    supported = set()
    for a, b in stable:
        edge = {a, b}
        if a != b and edge != pair:
            supported.update(pair & edge)
    if not supported:
        return {"service": None, "basis": "no_control"}
    if len(supported) == 2:
        return {"service": None, "basis": "both_stable"}
    return {"service": next(iter(pair - supported)), "basis": "opposite"}
