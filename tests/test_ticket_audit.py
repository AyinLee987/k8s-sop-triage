"""R405. A prior registration can be wrong even if it was tentative."""

import json
from collections import Counter

import pytest

from scripts import ticket_audit as r


def fixture():
    names = ["ts-a", "ts-b"]
    data = {
        "services": names,
        "pages": {
            k: {
                "samples": [600, 60],
                "metrics": [["ts-a_diskio", 0.04]],
                "eligible": True,
            }
            for k in "wxyz"
        },
    }
    traces = {
        k: {
            "eligible": k != "z",
            "trace": [["ts-a", "op_0", None, [6, 1, 3, 6, 1], 0.0]],
        }
        for k in "wxyz"
    }
    a = {"service": names[0], "dispatch": "hold", "sha": "masked"}
    b = {"service": names[1], "dispatch": "send", "sha": "hidden"}
    first = dict.fromkeys("wxyz", a)
    second = {"w": {"A": b}, "x": {"A": a}, "y": {"A": None}}
    return data, traces, first, second


@pytest.mark.parametrize("n", [1, 2, 51, 78])
def test_order(n):
    seq = r.schedule(range(n))
    assert seq == r.schedule(reversed(range(n)))
    values = list(seq.values())
    assert len(seq) == 2 * n
    counts = Counter()
    for i in range(0, 2 * n, 2):
        k, arm = values[i]
        l, other = values[i + 1]
        assert k == l and {arm, other} == {"J", "P"}
        counts[arm] += 1
    assert abs(counts["J"] - counts["P"]) <= 1


def test_same_evidence_exact_two_registration_fields():
    data, traces, first, second = fixture()
    plan, tasks = r.build(data, traces, first, second)
    assert {k for k, a in plan["jobs"].values()} == {"w", "x"}
    inputs = {}
    for j, (k, a) in plan["jobs"].items():
        task = tasks[j]
        assert task.seal() == plan["seal"][j]
        assert task.model == "gpt-6.2-sol" and task.seal()["effort"] == "high"
        text = task.prompts[j]
        assert "masked" not in text and "hidden" not in text
        assert ("wrong" in task.schema["properties"]) == (a == "J")
        assert ("wrong" in text) == (a == "J")
        body = json.loads(text.rsplit("\n", 1)[1])
        if a == "J":
            for field, source in [
                ("第一次登记", first[k]),
                ("第二次登记", second[k]["A"]),
            ]:
                assert body.pop(field) == {
                    x: source[x] for x in ("service", "dispatch")
                }
        raw = r.t.prompt(data["services"], data["pages"][k], traces[k]["trace"])
        assert body == json.loads(raw.rsplit("\n", 1)[1])
        inputs[k, a] = text
    assert inputs["w", "P"] == inputs["x", "P"]
    assert inputs["w", "J"] != inputs["x", "J"]


def test_no_filtered_valid_paths():
    data, traces, first, second = fixture()
    del second["w"]
    with pytest.raises(ValueError):
        r.build(data, traces, first, second)


def test_schema():
    plan, tasks = r.build(*fixture())
    for j, (_, a) in plan["jobs"].items():
        response = {"service": "ts-a", "evidence": "observed"}
        if a == "J":
            response["wrong"] = "both"
        marks = tasks[j].decode(j, response)
        assert "evidence" not in marks and "sha" in marks
        with pytest.raises(ValueError):
            tasks[j].decode(j, {**response, "service": "other"})
