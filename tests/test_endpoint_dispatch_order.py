"""Prior witnesses must not depend on request order, arrival order, or archive slot."""

from collections import Counter
from itertools import permutations

import pytest
from test_endpoint_dispatch import FIRST, MEMBERS, SECOND, _bad, _choices, _prefix
from test_endpoint_query import query

from triage import decision_drift

_OK = FIRST.replace("hosts", "addr").replace(".ip", "")
_BATCH = {
    "with_ports": _bad(MEMBERS),
    "address": _bad(),
    "also_address": _bad(FIRST.replace("hosts", "a")),
    "good": query(_OK, [{"addr": ["example"]}]),
    "unknown": query(".items[]|{x:.unsupported}"),
    "other_api": query(FIRST.replace("hosts", "a"), version="v1"),
}
_CASES = [
    (("with_ports", "good"), "hold", "conflicting_controls"),
    (("with_ports", "address"), "review", "field_omitted"),
    (("address", "also_address"), "offer", "drop_ip"),
    (("with_ports", "good", "address"), "hold", "conflicting_controls"),
    (("with_ports", "good", "other_api"), "hold", "unverified_history"),
    (("with_ports", "address", "other_api"), "hold", "unverified_history"),
    (("with_ports", "good", "unknown"), "hold", "unverified_history"),
]


def _simulate(names):
    seen = Counter()
    for order in permutations(names):
        history, ids = _prefix([_BATCH[k] for k in order], [query(SECOND)])
        first = next(i for i, m in enumerate(history) if m["role"] == "tool")
        replies = history[first:-1]
        assert len(replies) == len(names)
        previous = [r["id"] for r in history[first - 1]["tool_calls"]]
        for delivery in permutations(replies):
            h = [*history[:first], *delivery, history[-1]]
            for indices in permutations(range(1, len(names) + 1)):
                mapping = {**ids, **dict(zip(previous, indices, strict=True))}
                (proposal,) = _choices(h, mapping)
                assert proposal.call == len(names) + 1 and proposal.turn == 2
                by_slot = dict(zip(indices, order, strict=True))
                witnesses = {by_slot[n] for n in proposal.controls}
                assert witnesses == set(names) - {"unknown", "other_api"}
                seen[proposal.status, proposal.reason] += 1
    return seen


@pytest.mark.parametrize("names,status,reason", _CASES)
def test_all_three_permutations_have_one_dispatch_decision(names, status, reason):
    assert _simulate(names) == Counter({(status, reason): 8 if len(names) == 2 else 216})


def test_natural_pending_view_does_not_invent_a_gap_on_a_mixed_batch():
    from test_table_dispatch import _prefix as pending

    for order in permutations(("with_ports", "good")):
        h = pending([_BATCH[k] for k in order], [query(SECOND)])
        for reverse in (False, True):
            if reverse:
                h[3:5] = reversed(h[3:5])
            step = decision_drift.pending(h, compacted=False)
            assert step is not None and not step["gaps"] and "endpoint_changes" not in step
            # Still report the actual earlier error, independent of the retry.
            (prior,) = decision_drift.verified_actions(step)
            assert (prior["turn"], prior["issued"], prior["verified_from"]) == (
                1,
                order.index("with_ports") + 1,
                2,
            )
