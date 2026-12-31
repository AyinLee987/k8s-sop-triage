"""The standalone viewer must show only allowlisted categorical event data."""

import json

import pytest

from scripts import priority_trace_view as v


def test_embedded_records_and_filter_counts():
    rows = v.frames()
    page = v.PAGE.read_text(encoding="utf8")
    assert page == v.render(rows)
    data = json.loads(page.split("const rows=")[1].split(";")[0])
    assert rows == data
    assert len(data) == 42
    assert sum(len(r["batches"]) - 1 for r in data) == 784
    assert sum(len(b) for r in data for b in r["batches"]) == 1609
    assert sum(r["exact"] and not r["passed"] for r in data) == 14
    assert sum(r["empty"] for r in data) == 5
    assert sum(r["exact"] for r in data) == 23
    assert sum(bool(r["first"]) for r in data) == 30
    assert sum(not r["passed"] for r in data) == 18
    assert sum(len(r["speech"]) for r in data) == 88
    early = [r["registration"] for r in data]
    assert sum(not x["refs"] for x in early) == 8
    assert sum(set(x["refs"]) == set(x["targets"]) for x in early) == 13
    assert sum(len(set(x["refs"]) - set(x["targets"])) for x in early) == 20
    assert sum(x["short"] for x in early) == 468
    assert sum(x["available"] for x in early) == 523
    comparison = v.relay_result.verified()["comparison"]
    for arm in "ABC":
        slots = [arm + i for i in "12"]
        exact = [
            r["case"]
            for r in data
            if all(
                set(r["registration"]["final"][a] or {})
                == set(r["registration"]["targets"])
                for a in slots
            )
        ]
        assert exact == comparison["arms"][arm]["exact_cases"]
    assert sum(len(r["notes"]) for r in data) == 2
    assert {r["case"]: r["upstream"] for r in data if r["upstream"]} == {
        "FL03-r1": [{"service": "cartservice", "peer": False, "logs": [4, 5, 23, 24]}],
        "FL03-r3": [
            {"service": "cartservice", "peer": True, "logs": [3, 4, 16, 17, 18]}
        ],
        "FL04-r1": [
            {"service": "recommendationservice", "peer": False, "logs": [5, 8]}
        ],
    }
    for r in data:
        assert set(r["registration"]["refs"].values()) <= {
            event[0]
            for batch in r["batches"][: r["registration"]["cut"]]
            for event in batch
        }
        for ch, services in r["mentions"].items():
            assert services.keys() <= v.boutique.SERVICES
            for turns in services.values():
                assert set(turns) <= set(r["notes" if ch == "todo" else "speech"])
        reg = r["registration"]
        assert len(reg["sham"]) == len(reg["refs"])
        assert set(reg["final"]) == set(v.relay_result.score.RUNS)
        for reply in reg["final"].values():
            if reply is not None:
                assert reply.keys() <= v.boutique.SERVICES
                assert set(reply.values()) <= {e[0] for b in r["batches"] for e in b}
        assert r["exact"] == bool(r["alert"] and r["alert"] == r["first"])
        assert not r["batches"][-1]
        if r["trigger"]:
            assert set(r["alert"]) <= {e[0] for e in r["batches"][r["trigger"] - 1]}
        for c in r["causes"]:
            for name in ("metric", "data"):
                if point := c[name]:
                    assert point[1] in {e[0] for e in r["batches"][point[0] - 2]}
        for i, (n, tool, svc, outcome) in enumerate(
            (e for b in r["batches"] for e in b), 1
        ):
            assert n == i
            assert tool in v.TOOLS.values() and (
                svc is None or svc in v.boutique.SERVICES
            )
            assert outcome in v.CATEGORIES | {"data", "unknown"}
    assert "sop-lab-" not in page and "tool_call_id" not in page
    assert not any(x in page for x in ("http://", "https://", "<script src=", "fetch("))


def test_template_never_terminates_script_from_an_input():
    with pytest.raises(ValueError):
        v.render([])
    page = v.render([{"name": "</script>"}])
    assert page.count("</script>") == 1 and v.DELIMITER not in page
    assert "default-src 'none'" in page
