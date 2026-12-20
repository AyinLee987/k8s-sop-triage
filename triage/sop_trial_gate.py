"""Require a source-case improvement and check matched regressions on disjoint records."""

from . import feedback_pairs
from .redecision import require


def review(source, controls):
    """Paired development screen only. A pass never modifies or publishes an SOP."""
    require(type(source) is dict and source and type(controls) is dict and controls)
    require(not (source.keys() & controls.keys()))

    def compare(pairs):
        for key, pair in pairs.items():
            require(type(key) is str and key.strip() and type(pair) is tuple and len(pair) == 2)
            require(all(type(x) is bool for x in pair))
        results = feedback_pairs.transitions([(k, 0, *v) for k, v in pairs.items()])
        return {k: results[k] for k in ("left", "right", "both", "left_only", "right_only", "neither", "net")}

    inner, outer = compare(source), compare(controls)
    reasons = []
    if inner["net"] <= 0 or inner["left_only"]:
        reasons.append("source_not_improved")
    if outer["left_only"]:
        reasons.append("regression")
    if outer["net"] <= 0:
        reasons.append("no_transfer_gain")
    return {"source": inner, "controls": outer, "hold": reasons, "eligible_for_review": not reasons}
