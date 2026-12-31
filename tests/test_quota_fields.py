import copy

import pytest

from scripts import quota_fields as q


def row(identity, limit, replicas, revision, turn=2):
    return [
        [turn, turn - 1, turn],
        "shop",
        identity,
        {
            "limit": limit,
            "copies": replicas,
            "basis": "spec",
            "rev": revision,
            "created": None,
        },
    ]


def test_same_limit_and_missing_field():
    pair = [row(20, 80, 0, 1), row(21, 80, 1, 2)]
    assert q.versions(pair, "A")[0] == "no_drop"
    assert q.versions(pair, "B")[0] == "adjacent"
    pair[0][3]["limit"] = None
    assert q.versions(pair, "B")[0] == "no_limits"
    assert q.versions(pair, "C")[1]["missing"]


def test_removed_limit_cannot_hide_replica_conflict():
    before = [row(20, 80, 0, 1), row(21, 60, 1, 2), row(21, 10, 1, 2)]
    assert q.versions(before, "B")[0] == "conflict"
    assert q.versions(before, "C")[1]["limit_conflict"]
    before[-1][3]["copies"] = 0
    assert q.versions(before, "C")[0] == "conflict"


@pytest.mark.parametrize(
    "time,reason", [(15, "same_time"), (9, "reversed_time"), (20, "created")]
)
def test_creation_order_never_substitutes_for_adjacency(time, reason):
    rows = [row(20, 70, 0, None), row(21, 60, 1, 2)]
    rows[0][3]["created"] = 15
    rows[1][3]["created"] = time
    assert q.versions(rows, "A")[0] == reason


def test_future_conflicts_cannot_rewrite_the_first_eligible_batch():
    pair = [row(20, 80, 0, 1), row(21, 40, 1, 2)]
    x = {"turns": 6, "rs": pair, "readings": [[[3, 2, 4], "shop", 21, 1, 8, 10]]}
    assert q.replay(x)["strict"]["A"]["visible"] == 4
    pair.append(row(20, 80, 1, 1, 6))
    a = q.replay(x)["strict"]["A"]
    assert a["visible"] == 4 and a["lost"] and not a["end"]


def test_removing_limits_cannot_change_c_choices():
    for key, case in q.source.verified().items():
        stripped = copy.deepcopy(case)
        for e in stripped["rs"]:
            e[3].pop("limit", None)
        for mode, old in q.replay(case).items():
            if mode in ("strict", "wide"):
                new = q.replay(stripped)[mode]["C"]
                for field in ("visible", "selected", "names", "end", "lost", "batches"):
                    assert old["C"][field] == new[field], key


def test_original_reproduced():
    assert len(q.verified()["cases"]) == 42
