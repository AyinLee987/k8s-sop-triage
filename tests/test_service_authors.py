"""Check what the author actually saw, including correct answers without evidence."""

import json
from collections import Counter
from itertools import product
from pathlib import Path

import service_authors as trial

FULL = "PORTS:.spec.ports,SEL:.spec.selector"
MINIMAL = "KEY:.spec.ports[*].name,VALUE:.spec.ports[*].port,SEL:.spec.selector"


def _call(columns):
    return {"columns": "NAME:.metadata.name," + columns, "note": ""}


def _answers(refs):
    rows = {}
    for name, values in zip(
        trial.SERVICES, [(50051, True), (9090, True), (50051, False), (9090, False)], strict=True
    ):
        rows[name] = [values[0], refs, values[1], refs]
    return {"rows": rows, "note": ""}


def test_raw_cells_and_distinct_snapshots():
    data = trial.fixture()
    assert data["client"] == "v1.36.1"
    assert len(data["paths"]) == len(set(data["paths"])) == 28
    rows = data["rows"]
    assert len(rows) == 64
    observed = set()
    for row in rows:
        name = row["service"]
        sel = row["selector"]
        cells = dict(zip(data["paths"], row["cells"], strict=True))
        observed.add((name, tuple(row["names"]), tuple(row["ports"]), sel["app"] == "other", "track" in sel))
        assert cells[".metadata.name"] == cells[".metadata.labels.app"] == name
        assert (
            cells[".spec.selector"]
            == "map[app:" + sel["app"] + (" track:canary" if "track" in sel else "") + "]"
        )
        assert cells[".spec.selector.app"] == sel["app"]
        assert cells[".spec.selector.track"] == sel.get("track", "<none>")
        assert cells[".spec.ports[*].name"] == ",".join(row["names"])
        assert cells[".spec.ports[*].port"] == ",".join(map(str, row["ports"]))
        assert cells[".spec.ports[*].targetPort"] == "50051,9090"
        for suffix in ("", ".name", ".port", ".targetPort", ".protocol"):
            assert cells[".spec.ports[]" + suffix] == cells[".spec.ports[0]" + suffix]
            assert cells[".spec.ports[*]" + suffix] == ",".join(
                cells[f".spec.ports[{i}]" + suffix] for i in range(2)
            )
        assert cells[".spec.ports"] == "[" + cells[".spec.ports[0]"] + " " + cells[".spec.ports[1]"] + "]"
    assert observed == set(
        product(
            trial.SERVICES,
            [("grpc", "metrics"), ("metrics", "grpc")],
            [(50051, 9090), (9090, 50051)],
            (False, True),
            (False, True),
        )
    )


def test_guesses_and_full_queries_on_the_same_ground_truth():
    for projection, expected in (
        (FULL, 8),
        (MINIMAL, 8),
        (MINIMAL.replace("[*]", "[0]"), 6),
        (MINIMAL.replace("[*]", "[]"), 6),
        (MINIMAL + ".app", 5),
        (MINIMAL.replace(".port,", ".targetPort,"), 4),
        ("KEY:.spec.ports[].name,VALUE:.spec.ports[].port,SEL:.spec.selector.app", 3),
    ):
        result = Counter(trial.assess([_call(projection)], _answers([1])).values())
        assert result == Counter(supported=expected, unsupported=8 - expected)


def test_shadows_cannot_be_told_apart_even_with_all_rows():
    for name in trial.SERVICES:
        row = trial.actual(name)
        for field, projection in enumerate(("P:.spec.ports[*].port", "L:.metadata.labels.app")):
            shadows = trial.counterexamples(row, [_call(projection)], [1], field)
            assert shadows and all(alt["service"] == name for alt in shadows)
            if field == 0:
                assert any(
                    alt["ports"] == row["ports"] and alt["selector"] == row["selector"] for alt in shadows
                )
            else:
                assert any(alt["ports"] == row["ports"] and alt["names"] == row["names"] for alt in shadows)
        if trial.truth(row)[1]:
            assert trial.counterexamples(row, [_call("S:.spec.selector.app")], [1], 1)


def test_only_cited_successful_reads_count():
    calls = [_call("FIRST:.spec.ports[0].port"), _call(FULL)]
    assert set(trial.assess(calls, _answers([1])).values()) == {"unsupported"}
    assert set(trial.assess(calls, _answers([2])).values()) == {"supported"}
    for session in range(3):
        assert trial.prompt(session).count("shippingservice") == 1
        assert "请求 #2" in trial.reply(session, calls)
        assert "targetPort" not in trial.reply(session, calls[:1])
        assert "模拟器未收录" in trial.reply(session, [_call("FIRST:.spec.ports[3].port")])
    answer = _answers([2])
    answer["rows"]["shippingservice"] = [9090, [2], None, []]
    assert Counter(trial.assess(calls, answer).values()) == Counter(wrong=1, unknown=1, supported=6)


def test_frozen_initial_submissions_and_reviews():
    path = Path(__file__).with_name("fixtures") / "service_author_responses.json"
    submissions = json.loads(path.read_text(encoding="utf8"))
    assert len(submissions) == 3
    assert len({s["calls"][0]["columns"] for s in submissions}) == 1
    for i, record in enumerate(submissions):
        assert len(record["calls"]) == 1
        shown = trial.reply(i, record["calls"]).splitlines()[2:6]
        assert [r.split("\t")[0] for r in shown] == list(record["initial"]["rows"])
        assert record["review"] == record["initial"]
        assert Counter(trial.assess(record["calls"], record["initial"]).values()) == Counter(supported=8)
