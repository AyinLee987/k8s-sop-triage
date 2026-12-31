import pytest

from scripts import column_result as r


def test_reference_tracks_which_side_of_a_pair_survives():
    def row(i, v, limit):
        return [
            [i, 1, 2],
            "frontend",
            v,
            {"copies": v - 1, "basis": "spec", "limit": limit, "rev": v},
        ]

    version = [row(1, 1, 300), row(1, 2, 30)]
    readings = [
        [[2, 2, 3], "frontend", 2, 2, 5, 20],
        [[3, 9, 10], "frontend", 2, 2, 5, 20],
    ]
    doc = {"rs": version, "readings": readings}
    record = {
        "rs": [[None, None, 1, 1], [None, None, 2, 2]],
        "readings": [[0, 2, 0, 2], [0, 2, 0, 2]],
        "cut": 8,
    }

    def cite(arm, issued):
        return r.cited(doc, record, arm, "frontend", issued, arm == "D")

    assert cite("D", 1) == "paired_rs"
    assert cite("C", 1) == "drop_rs"
    assert cite("A", 1) == "no_intact_target_row"
    assert cite("D", 2) == "paired_metric"
    assert cite("A", 2) == "positive_metric"
    assert cite("D", 3) == "no_intact_target_row"


def test_complete_block_is_required():
    with pytest.raises((ValueError, KeyError)):
        r.assemble({})


def test_same_eight_attempts_recomputed():
    obj = r.verified()
    result = obj["comparison"]
    assert obj["usage"]["calls"] == 336
    assert all(sum(c.values()) == 42 for c in obj["references"]["counts"].values())
    assert len(obj["references"]["detail"]) == 21
    assert all(
        set(row) == set(r.score.RUNS) for row in obj["references"]["detail"].values()
    )
    for arm in result["arms"].values():
        assert (
            arm["n"] == 42
            and arm["groups"]["development"]["n"] == 4
            and arm["groups"]["other"]["n"] == 17
        )
    assert result["advance"] == (
        result["complete"] and all(result["vs"][arm]["passed"] for arm in "AC")
    )


def test_posthoc_joint_service_review():
    obj = r.verified()
    stage = r.first.verified()
    votes = r.sessions.values(obj["block"], r.sessions.verified())
    cpu = r.audit.prev.cpu.cpu(votes, stage)
    dual = {k for k, v in stage["truth"].items() if len(v) == 2}
    joint = []
    for key in sorted(dual):
        (other,) = set(stage["truth"][key]) - {cpu[key]}
        for v in votes[key].values():
            joint.append((key, len(v), cpu[key] in v, other in v))
    assert len(joint) == 96
    assert sum(size > 1 for _, size, _, _ in joint) == 39
    assert sum(x and y for _, _, x, y in joint) == 0
    assert sum(x for _, _, x, _ in joint) == 64
    assert [k for k, _, _, y in joint if y] == ["FL08-r3"] * 8
    assert all(
        votes[k][run] == stage["truth"][k]
        for k in ("FL05-r1", "FL09-r1", "FL09-r3")
        for run in r.score.RUNS
    )
