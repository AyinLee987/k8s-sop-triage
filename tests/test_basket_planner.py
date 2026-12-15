"""Independent decision trees over complete synthetic three-window replies."""

from collections import defaultdict
from functools import cache
from itertools import combinations, product

import pytest
from test_journey_evidence_oracle import HISTORIES, external

from triage.basket_review import state

OPS = ("http", "before", "write", "order", "charge")
SLOTS = ("bb0011", "cc0022", "aa0033")


def worlds():
    for windows in product(HISTORIES, repeat=3):
        for slot, (hop, _, added, order, _) in zip(SLOTS, windows):
            # HTTP identifies the target. All other lookups disclose the entire page.
            replies = ((slot, hop), *tuple(zip(*windows))[1:])
            yield replies, (slot, hop, added, order)


REPLIES, TRUTH = zip(*worlds())
ALL = tuple(range(len(TRUTH)))


def indistinguishable(ids, columns):
    by_reply = defaultdict(list)
    for i in ids:
        by_reply[tuple(REPLIES[i][j] for j in columns)].append(i)
    return {key: tuple(group) for key, group in by_reply.items()}


def oracle(menu):
    # Grade against the strongest whole fields knowable with the complete menu.
    labels = {}
    for ids in indistinguishable(ALL, menu).values():
        values = zip(*(TRUTH[i] for i in ids))
        answer = tuple(col[0] if len(set(col)) == 1 else None for col in values)
        labels.update(dict.fromkeys(ids, answer))

    @cache
    def tree(ids):
        answers = {labels[i] for i in ids}
        if len(answers) == 1:
            return (0, 0), answers.pop(), {}
        # Try every informative first query, including every non-HTTP page
        # before the target is known. Subsequent choices may depend on its reply.
        branches = {}
        for op in menu:
            replies = indistinguishable(ids, (op,))
            if len(replies) == 1:
                continue
            children = [tree(group)[0] for group in replies.values()]
            branches[op] = min(b for b, _ in children), max(w for _, w in children)
        depths = tuple(1 + min(column) for column in zip(*branches.values()))
        return depths, None, branches

    return tree


def observation(op, answer):
    if op:
        reply = dict(zip(SLOTS, external(answer)))
    else:
        slot, hop = answer
        failure = (
            [["POST", "/cart", 500]] if hop == "POST" else [["POST", "/cart", 302], ["GET", "/cart", 500]]
        )
        hops = [["GET", "/product", 200], *failure, ["POST", "/cart/checkout", 200]]
        reply = {"slot": slot, "hops": hops}
    return {"op": OPS[op], "reply": reply}


def test_one_lookup_left_before_http_depends_on_which_slot_is_the_target():
    # Repeated reads leave only one step. An empty order settles the write,
    # but two A items may be old or newly added when POST itself failed.
    orders = observation(3, ((0, 0), (0, 0), (2, 0)))
    rows = [orders, orders]
    unknown = state(OPS, rows)
    assert (unknown.cost().best, unknown.cost().worst) == (1, 2)
    assert (unknown.after("http").best, unknown.after("http").worst) == (0, 1)
    for slot in SLOTS[:2]:
        resolved = state(OPS, [*rows, observation(0, (slot, "POST"))])
        assert resolved.answer() == [slot, "POST", False, [0, 0]]
    with pytest.raises(ValueError):
        state(OPS, [*rows, observation(0, (SLOTS[2], "POST"))]).answer()


@pytest.mark.parametrize("mask", range(16))
def test_all_source_menus_and_observation_prefixes(mask):
    menu = (0, *(i for i in range(1, 5) if mask & (1 << (i - 1))))
    sources = [OPS[j] for j in menu]
    tree = oracle(menu)
    for size in range(4):
        for seen in combinations(menu, size):
            checked = set()
            for key, ids in indistinguishable(ALL, seen).items():
                if 0 in seen:
                    # Only after HTTP, vary each target slot and its observations
                    # once. The oracle still considers all remaining decoy replies.
                    target = SLOTS.index(key[0][0])
                    tag = (key[0], *(values[target] for values in key[1:]))
                    if tag in checked:
                        continue
                    checked.add(tag)
                rows = [observation(i, reply) for i, reply in zip(seen, key)]
                if 0 in seen and key[0][0] == SLOTS[-1]:
                    rows.reverse()
                actual = state(sources, rows)
                depth, answer, branches = tree(ids)
                plan = actual.cost()
                assert (plan.best, plan.worst) == depth, (seen, key)
                if answer is None:
                    with pytest.raises(ValueError):
                        actual.answer()
                    assert actual.after(plan.next_op).worst + 1 == plan.worst
                else:
                    assert actual.answer() == external(answer)
                for op in menu:
                    after = actual.after(OPS[op])
                    # Re-reading immutable evidence consumes a step but gives no new facts.
                    assert (after.best, after.worst) == branches.get(op, depth), (seen, key, op)
