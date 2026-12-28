import pytest

from scripts import combined_tools as t


@pytest.fixture
def material(tmp_path, monkeypatch):
    monkeypatch.setattr(
        t.d, "design", lambda: {"01": ("rpc", "B", 1), "02": ("rpc", "A", 1)}
    )
    sessions = {
        key: (
            {"versions": ["核查前端调用方向，查两容器分别限流。"]},
            {"events": "event"},
        )
        for key in ("01", "02")
    }
    t.pack(tmp_path, sessions)
    for r in "ab":
        rows = t.h.get(tmp_path / r / "notes.json")
        actions = []
        grades = []
        for row in rows:
            tag = row["id"]
            actions.extend(
                [
                    [tag, "R", "核查前端调用方向", "current", "发起人"],
                    [tag, "P", "查两容器分别限流", "current", "容器周期"],
                ]
            )
            grades.extend(
                [[tag, "R", "outside", "缺现场跟踪"], [tag, "P", "counts", "分容器"]]
            )
        t.h.put(tmp_path / r / "actions.json", actions)
        t.h.put(tmp_path / r / "grades.json", grades)
    return sessions


def test_session_rows_no_text(tmp_path, material):
    head, *rows = t.rows(tmp_path, material)
    assert len(rows) == 4
    assert all(len(row) == len(head) for row in rows)
    assert "分容器" not in str(rows)
    assert [row[-3:] for row in rows] == [(0, 0, 0), (0, 1, 1)] * 2


@pytest.mark.parametrize(
    "fault",
    ["changed", "id", "unknown", "time", "quote", "repeat", "empty", "rpc", "missing"],
)
def test_exact_reading_and_negative_control(tmp_path, material, fault):
    path = tmp_path / "a"
    source = path / (
        "notes.json"
        if fault == "changed"
        else "grades.json"
        if fault in ("rpc", "unknown")
        else "actions.json"
    )
    rows = t.h.get(source)
    if fault == "changed":
        rows[0]["text"] = "查别的"
    elif fault == "id":
        rows[0][0] = "unknown"
    elif fault == "unknown":
        rows[0][2] = "almost"
    elif fault == "rpc":
        rows[0][2] = "counts"
    elif fault == "time":
        rows[1][3] = "incident"
    elif fault == "quote":
        rows[1][2] = "not stated"
    elif fault == "repeat":
        rows[1] = rows[0]
    elif fault == "empty":
        rows[1][2] = ""
    else:
        rows.pop()
    source.write_text(t.h.encode(rows), encoding="utf8")
    with pytest.raises(ValueError):
        list(t.rows(tmp_path, material))


def test_disjoint_or_historical_never_credited():
    x = (1, 3, "current", "abc", "counts")
    assert t.shared(x, x)[-1] == 1
    assert t.shared(x, (3, 6, *x[2:]))[-1] == 0
    assert t.shared(x, (1, 3, "incident", "xyz", "timing"))[-1] == 0
    assert t.shared(x, (1, 3, "current", "xyz", "outside"))[-1] == 0
