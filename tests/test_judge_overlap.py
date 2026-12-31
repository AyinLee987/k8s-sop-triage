import pytest

from scripts import judge_overlap as source


def test_paired_archives():
    data = source.verified()
    assert len(data) == 146
    assert len({x["input"] for x in data.values()}) == 145
    assert data["365-FV07/original/1"] == data["367-FV07/original/1"]
    key = "367-FV07/G/2"
    assert [k for k, v in data.items() if v["votes"][0] != v["votes"][1]] == [key]
    assert data[key]["same_literal_quote"][1]
    assert data[key]["votes"][0]["causes"][1] == ["没定", "-"]
    assert data[key]["votes"][1]["causes"][1] == ["对", "对"]


def test_identity_change_is_detected(monkeypatch):
    edited = source.h.get(source.DOC)
    edited["365-FV07/original/1"]["input"] = "e" * 64
    monkeypatch.setattr(source.h, "get", lambda _: edited)
    with pytest.raises(ValueError):
        source.verified()


def test_historical_ballot_change_is_detected(monkeypatch):
    old_get = source.h.get
    study = source.historical.STUDIES["313"]
    edited = old_get(study.DOC)
    edited["data"]["grades"]["001"]["marks"]["extra"] += 1
    monkeypatch.setattr(
        source.h, "get", lambda path: edited if path == study.DOC else old_get(path)
    )
    with pytest.raises(ValueError):
        source.verified()
