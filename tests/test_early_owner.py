import pytest

from scripts import early_owner as t


def sample(action="dispatch", kind="app", page=101):
    return {"service": "adservice", "action": action, "mechanism": kind, "page": page}


def test_watch_and_uncertainty_not_dispatch():
    assert t.mark({"entries": []}, [0]) == {"entries": []}
    assert t.mark({"entries": [sample("watch", "unknown")]}, [101])
    with pytest.raises(ValueError):
        t.mark({"entries": [sample(kind="unknown")]}, [101])


def test_evidence_and_original_row_ranges():
    with pytest.raises(ValueError):
        t.mark({"entries": [sample(page=301)]}, [101])
    with pytest.raises(ValueError):
        t.mark({"entries": [sample(), sample()]}, [101])
    for bad in ([0], [2], [1, 1], [True], ["1"]):
        with pytest.raises(ValueError):
            t.mark({"entries": [], "retract": bad}, [101], [sample()])
    assert t.mark({"entries": [], "retract": [1]}, [101], [sample()])


def test_paired_prefix_and_no_after_cut_rows():
    docs = {
        s: {"base": {"row": "clean"}, "extra": {"control": "additional measurement"}}
        for s in t.CASES
    }
    meta = {s: {"usable": [0, 101]} for s in docs}
    with pytest.raises(ValueError):
        t.project({"base": {"row": "FV07"}})
    first = t.stage(docs, meta)
    assert len(first.jobs) == 10
    assert not any("additional measurement" in p for p in first.prompts.values())
    observed = {(s, i): [sample()] for s in t.CASES for i in (1, 2)}
    del observed["H03", 1]
    follow = t.stage(docs, meta, observed)
    assert len(follow.jobs) == 18
    for k, (s, arm, i) in follow.jobs.items():
        assert (s, i) in observed
        prompt = follow.prompts[k]
        assert ("additional measurement" in prompt) == (arm == "B")
        latest = {"entries": [sample(page=301)], "retract": []}
        if arm == "A":
            with pytest.raises(ValueError):
                follow.decode(k, latest)
        else:
            assert follow.decode(k, latest) == latest


def test_frozen():
    plan = t.verified()
    assert len(plan["jobs"]) == 10
    assert plan["seal"]["model"] == "gpt-6.2-sol"
    for m in plan["meta"].values():
        assert 0 < m["cut"] < m["total"] and m["early_ms"] > 0
        assert m["front_span_s"][0] < 0 < m["front_span_s"][1]
        assert max(n for n in m["usable"] if n < 100) == m["cut"]
        assert m["pod_rows"] == 15 and m["probe_rows"] == 16
