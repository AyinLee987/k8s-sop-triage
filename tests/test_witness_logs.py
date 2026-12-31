"""Synthetic logs and traces. No model, network or raw incident data."""

import json

import pytest

from scripts import witness_logs as w

T = "ab" * 16
U = "cd" * 16
S = "ef" * 8
P = "aa" * 8
EPOCH = 1700000000


@pytest.mark.parametrize(
    "msg",
    [
        f"trace_id={T} spanID={S}",
        json.dumps({"Trace.Id": T.upper(), "Span-Id": S}),
        json.dumps(json.dumps({"trace": "projects/test/traces/" + T, "span": S})),
        f"x-b3-traceid: {T} x-b3-spanid: {S}",
    ],
)
def test_explicit_keys(msg):
    flags, ids = w.identify(msg)
    assert {
        "trace_field",
        "span_field",
        "hex16",
        "hex32",
        "trace",
        "span",
        "pair",
    } <= flags
    assert ids == (T, S, None)


def test_parent_is_not_the_local_span():
    header = f"00-{T}-{P}-01"
    for text in [header, "TraceParent: " + header]:
        flags, ids = w.identify(text)
        assert "valid_parent" in flags and "pair" not in flags
        assert ids == (T, None, None)
    assert w.identify("traceparent=" + header + " span=" + S)[1] == (T, S, None)
    for bad in [
        header.upper(),
        "ff" + header[2:],
        header.replace(P, "0" * 16),
        header + "-01",
    ]:
        assert w.identify("traceparent=" + bad)[1] == (None, None, None)


def test_ambiguous_and_unbound_values_do_not_become_trace_keys():
    assert w.identify("trace=" + T + " trace_id=" + U)[1][0] is None
    assert w.identify("stacktrace: " + T)[1] == (None, None, T)
    assert w.identify("x" + T + " other " + S)[1] == (None, None, None)
    assert w.identify("trace_id=" + "0" * 32 + " span=" + "0" * 16)[1] == (
        None,
        None,
        None,
    )
    assert w.identify("trace=" + S)[1] == (S, None, None)


def test_scan_counts_three_nested_populations_without_leaks():
    duckdb = pytest.importorskip("duckdb")
    with duckdb.connect() as db:
        db.execute(
            'create table raw ("timestamp" bigint, container_name varchar, message varchar)'
        )
        db.executemany(
            "insert into raw values (?,?,?)",
            [
                (EPOCH - 1, "checkout", "error trace=" + T),
                (EPOCH, "CHECKOUT", "FAILED TO SEND ORDER CONFIRMATION trace=" + T),
                (EPOCH + 1, "checkout", "panic " + U),
                (EPOCH + 20, "checkout", "trace_id=" + T),
                (EPOCH + 22, "mail", "error trace=" + T),
                (EPOCH + 599, "checkout", "error span=" + S),
                (EPOCH + 600, "checkout", "error trace=" + T),
                (EPOCH, "checkout", None),
            ],
        )
        row, ids = w.scan(db, EPOCH, "checkout")
    assert [row[k]["rows"] for k in w.LAYERS] == [8, 6, 3]
    assert [row[k]["trace"] for k in w.LAYERS] == [5, 3, 1]
    assert row["emitter_hits"]["phrase"] == 1
    assert ids == [(T, None, None), (None, None, U)]
    assert all(
        word not in json.dumps(row) for word in (T, U, S, "CHECKOUT", str(EPOCH))
    )


def test_column_values_are_checked_even_with_an_uninteresting_message():
    duckdb = pytest.importorskip("duckdb")
    with duckdb.connect() as db:
        db.execute(
            'create table raw ("timestamp" bigint, container_name varchar, message varchar, traceID varchar, spanID varchar)'
        )
        db.execute("insert into raw values (?,?,?,?,?)", [EPOCH, "c", "error", T, S])
        row, ids = w.scan(db, EPOCH, "c")
    assert row["emitter_hits"]["pair"] == 1
    assert ids == [(T, S, None)]


def test_join_respects_scope_multiplicity_and_explicit_error():
    duckdb = pytest.importorskip("duckdb")
    us = EPOCH * 10**6
    with duckdb.connect() as db:
        db.execute(
            "create table raw (traceID varchar, spanID varchar, serviceName varchar, operationName varchar, startTime bigint, statusCode int)"
        )
        db.executemany(
            "insert into raw values (?,?,?,?,?,?)",
            [
                (T, S, "c", "op", us, 1),
                (T, P, "c", "op", us + 1, 500),
                (U, S, "c", "op", us + 1, 1),
                (U, P, "c", "op", us, 0),
                (U, P, "c", "op", us, 204),
                (U, P, "c", "op", us, None),
                (U, P, "other", "op", us, 1),
                (U, P, "c", "other", us, 1),
                (U, P, "c", "op", us - 1, 1),
                (U, P, "c", "op", us + 600 * 10**6, 1),
            ],
        )
        head = ["c", "op", None, [6, 3, 0], 0]
        result = w.compare(
            db, EPOCH, head, [(T, S, None), (T, S, None), (U, S, None), (None, None, U)]
        )
        assert result == {
            "errors": 3,
            "trace_unique": 1,
            "trace_one_to_one": 1,
            "pair_unique": 3,
            "pair_one_to_one": 1,
            "unlabeled32_unique": 1,
        }
        db.execute(
            "insert into raw values (?,?,?,?,?,?)", [U, S, "d", "other", us - 1, 0]
        )
        assert w.compare(db, EPOCH, head, [(U, S, None)])["pair_unique"] == 0


def test_no_trace_download_without_usable_emitter_key(tmp_path, monkeypatch):
    duckdb = pytest.importorskip("duckdb")
    if duckdb.__version__ != "1.4.3":
        pytest.skip("the pinned extraction checks the engine version")
    file = tmp_path / "fixture.parquet"
    with duckdb.connect() as db:
        db.execute(
            'create table raw ("timestamp" bigint, container_name varchar, message varchar)'
        )
        db.executemany(
            "insert into raw values (?, ?, ?)",
            [(EPOCH, "c", "failed " + S), (EPOCH, "d", "error trace_id=" + T)],
        )
        db.table("raw").write_parquet(str(file))
    requested = []

    class Fake:
        def parquet(self, key):
            requested.append(key)
            assert key in {"cases.parquet", "case/logs.parquet"}
            return file.read_bytes()

    monkeypatch.setattr(w, "Reader", Fake)
    monkeypatch.setattr(w.s, "order", lambda *_: {"u001": ("case", EPOCH, 1)})
    ref = {
        "n": 2,
        "services": {"c": [[0, 0], [1, 1]], "d": [[0, 0], [1, 1]]},
        "unmapped": [[0, 0], [0, 0]],
    }
    monkeypatch.setattr(w.logs, "verified", lambda: {"u001": ref})
    monkeypatch.setattr(
        w.status_archive, "verified", lambda: {"u001": {"tools": {"A": [["c"]]}}}
    )
    data = w.build()
    assert requested == ["cases.parquet", "case/logs.parquet"]
    monkeypatch.setattr(w, "DIGEST", w.h.digest(data))
    monkeypatch.setattr(w.h, "get", lambda _: data)
    entry = w.verified()["u001"]
    assert entry["matches"] is None and entry["emitter_hits"]["hex16"] == 1
    assert entry["after"]["trace"] == 1
    entry["matches"] = {}
    with pytest.raises(ValueError):
        w.verified()
