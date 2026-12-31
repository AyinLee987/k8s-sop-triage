import pytest

from scripts import trace_erasure_view as view


def test_project_join_and_guard():
    groups = view.r.t.verified()["groups"]
    records = view.r.t.prev.verified()["records"]
    traces = view.r.t.s.inputs()
    for k, block in groups.items():
        trace = traces[k]["trace"]
        record = records[k]
        sample = {arm: [None, None] for arm in view.r.t.ARMS}
        projected = view.project(k, block, record, trace, sample)
        assert projected["keep"]["P"] == [v["id"] for v in projected["support"]]
        assert len(projected["answers"]) == 5
        with pytest.raises(ValueError):
            view.project(k, block, record, trace[:13], sample)
        with pytest.raises(ValueError):
            view.project(k, block, record, trace, {**sample, "A": [None, None]})
