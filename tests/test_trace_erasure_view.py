import pytest

from scripts import trace_erasure_view as view


def test_archived_page_round_trip():
    assert view.render() == view.DOC.read_text(encoding="utf8")
    main, detail = view.r.verified()
    assert set(main["follow"]) == set(detail["cases"])
    data = view.payload()
    assert len(data) == 9
    assert sum(len(row["answers"]) for row in data.values()) == 55
    for key, row in data.items():
        assert len(row["trace"]) == 20
        answers = {**main["choices"][key], **detail["choices"].get(key, {})}
        assert answers == row["answers"]
        for arm, pair in answers.items():
            assert len(pair) == 2 and all(pair)
            assert set(row["keep"][arm]).issubset(range(1, 21))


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
