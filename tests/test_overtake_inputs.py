"""R319. Synthetic frontend logs and in-memory study locks only."""

import json

import pytest

from scripts import overtake_inputs as o

DAY = "2026-11-01T12:30:00"
FIRST = o.records.timestamp_ns(DAY + "Z")
LAST = FIRST + 10**9
A = "/product/ABCDEFGHIJ"
B = "/product/ZYXWVUTSRQ"


def line(key, ns, ms=None, path=A, background=False):
    stamp = f"{DAY}.{ns:09d}Z"
    data = {
        "http.req.id": "private-" + key,
        "http.req.method": "GET",
        "http.req.path": path,
        "session": min(o.records.remediate.AMBIENT_SESSIONS) if background else "user",
        "timestamp": stamp,
        "message": o.records.START if ms is None else o.records.END,
    }
    if ms is not None:
        data.update({"http.resp.status": 200, "http.resp.took_ms": ms})
    return stamp + " " + json.dumps(data)


def front(text):
    items, stats = o.records.pairs(text, FIRST, LAST)
    return {
        "step": 3,
        "digest": o.records.live.checksum(text),
        "stats": stats,
        **o.records.compress(items),
    }


def test_keep_only_relative_times_and_line_order_after_clock_checks():
    text = "\n".join(
        [
            line("bad", 10, path=B),
            line("bad", 9, 0, B),
            line("x", 0),
            line("y", 30_000_000, path=B, background=True),
            line("z", 20_000_000),
            line("y", 210_000_000, 178, B, True),
            line("cart", 40_000_000, path="/cart"),
            line("cart", 48_000_000, 8, "/cart"),
            line("late", 80_000_000),
            line("late", 152_000_001, 70),
            line("z", 180_000_000, 162),
            line("x", 320_000_000, 320),
            line("unpaired", 400_000_000),
        ]
    )
    page = front(text)
    view = o.extract(text, FIRST, LAST, page)
    assert view == {
        "step": 3,
        "digest": page["digest"],
        "stats": {"reversed_clock": 1, "unpaired": 1},
        "n_product": 5,
        "clock_drop": 2,
        "rows": [
            [0, 320_000_000, 2, 320, False, 0],
            [30_000_000, 210_000_000, 0, 178, True, 1],
            [20_000_000, 180_000_000, 1, 162, False, 0],
        ],
    }


def test_empty_product_set_is_not_a_missing_page():
    text = line("a", 0, path="/cart") + "\n" + line("a", 10**7, 10, "/cart")
    view = o.extract(text, FIRST, LAST, front(text))
    assert view["n_product"] == view["clock_drop"] == 0 and view["rows"] == []


def test_no_drift_from_the_locked_page_or_window():
    text = line("a", 0) + "\n" + line("a", 10**7, 10)
    page = front(text)
    for key, wrong in (("digest", "x"), ("stats", {"unpaired": 1}), ("ambient", [1])):
        with pytest.raises(ValueError):
            o.extract(text, FIRST, LAST, {**page, key: wrong})
    with pytest.raises(ValueError):
        o.extract(text, FIRST + 1, LAST, page)
    fractional = line("a", 0) + "\n" + line("a", 10**7, 10.1)
    with pytest.raises(ValueError):
        o.extract(fractional, FIRST, LAST, front(fractional))


def test_read_only_first_of_repeated_digests_and_check_bounds(tmp_path):
    record = {"slot": "s", "seats": {"A": "a"}}
    scene = tmp_path / "s"
    scene.mkdir()
    (scene / "since").write_text(DAY + "Z")
    (scene / "until").write_text("2026-11-01T12:30:01Z")
    folder = tmp_path / "seats" / "a" / "observed"
    folder.mkdir(parents=True)
    text = line("a", 0) + "\n" + line("a", 10**7, 10)
    page = front(text)
    assert o._read(tmp_path, record, None) is None
    with pytest.raises(ValueError):
        o._read(tmp_path, record, page)
    for n in (1, 2):
        data = {"sha": page["digest"], "data": text}
        (folder / f"{n:02d}.json").write_text(json.dumps(data))
    assert o._read(tmp_path, record, page) == o.extract(text, FIRST, LAST, page)
    (scene / "until").write_text(DAY + "Z")
    with pytest.raises(ValueError):
        o._read(tmp_path, record, None)


def test_nine_scenes_bound_to_both_study_locks(monkeypatch, tmp_path):
    cases = ("H01", "H02", "H03", "H04")
    old = {k: {"front": "old" + k} for k in (*cases, "FL08")}
    new = {"observations": {k: {"cues": {"front": "new" + k}} for k in cases}}
    monkeypatch.setattr(o.jitter_delays.cues, "load_inputs", lambda: old)
    monkeypatch.setattr(o.records, "recover", lambda root: old)
    monkeypatch.setattr(o.jitter_score, "load_inputs", lambda: new)
    monkeypatch.setattr(o.jitter_score.audit, "complete", lambda folder: new)
    monkeypatch.setattr(o.jitter_score.trial, "freeze", lambda papers: papers)
    monkeypatch.setattr(
        o.records.earlier.sessions.audit,
        "receipt",
        lambda folder: [{"case": "FL07"}, {"case": "FL08"}],
    )
    for audit in (o.records.timing.audit, o.jitter_score.audit):
        monkeypatch.setattr(
            audit, "receipt", lambda folder: [{"case": k} for k in cases]
        )
    monkeypatch.setattr(o, "_read", lambda folder, record, front: front)
    assert o.recover(tmp_path) == {
        "R313-FL08": "oldFL08",
        **{"R316-" + k: "old" + k for k in cases},
        **{"R318-" + k: "new" + k for k in cases},
    }
    monkeypatch.setattr(o.jitter_score.trial, "freeze", lambda papers: {})
    with pytest.raises(ValueError):
        o.recover(tmp_path)
    monkeypatch.setattr(o.jitter_score.trial, "freeze", lambda papers: papers)
    monkeypatch.setattr(o.records, "recover", lambda root: {})
    with pytest.raises(ValueError):
        o.recover(tmp_path)
