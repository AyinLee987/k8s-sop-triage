"""R412. Validate completed calls and exact endpoint names without network access."""

import pytest

from scripts import telecom_coverage as r


def test_csv_split_utf8_newline_and_final_partial_record():
    data = "表,一\r\na,b\nc,中".encode()
    assert list(r.lines(bytes([x]) for x in data)) == ["表,一\r\n", "a,b\n", "c,中"]


def test_call_boundaries_pairing_and_missing_durations():
    def line(start, ms="2", a="pod", b="db"):
        return ["JDBC", str(start), ms, "False", "x", "id", "pid", a, b, "unknown"]

    rows = iter(
        [
            r.CALLS.split(","),
            line(0),
            line(599998),
            line(1199998),
            line(5, a="pod2"),
            line(9, ms="-2"),
        ]
    )
    meta, c, p = r.traces(rows, r.zones({"d": (600000, False)}), {"pod"}, {"db"})
    assert c == {("d", 0): 2, ("d", 1): 1}
    assert p == {("d", 0, "pod", "db"): 1, ("d", 1, "pod", "db"): 1}
    assert meta["invalid_time"] == 1


def test_overlapping_windows_recorded_separately():
    spans = r.zones({"e": (600000, True), "b": (900000, True)})
    rows = iter(
        [
            r.CALLS.split(","),
            ["JDBC", "699999", "1", "False", "x", "", "", "a", "b", ""],
        ]
    )
    _, calls, _ = r.traces(rows, spans, {"a"}, {"b"})
    assert calls == {("e", 1): 1, ("b", 0): 1}


def test_duplicate_metric_timestamps_never_increase_coverage():
    line = ["i", "n", "b", "999", "1", "db_004"]
    bounds = r.zones({"d": (600000, False)})
    n, obs = r.metrics(iter([r.COLUMNS.split(","), line, line]), "service", bounds)
    assert n == 2 and obs == {"db_004": {("d", 0): {999}}}
    with pytest.raises(ValueError):
        r.metrics(iter([r.COLUMNS.split(","), line]), "pod", bounds)


def test_skip_empty_physical_records_and_keep_missing_fields(monkeypatch):
    source = r.Source()
    monkeypatch.setattr(source, "blocks", lambda key: [b"a,b\n\nc,\n\n"])
    assert list(source.rows("events")) == [["a", "b"], ["c", ""]]
