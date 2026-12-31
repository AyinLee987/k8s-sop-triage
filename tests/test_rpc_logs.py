"""Synthetic data only. No network or incident annotations."""

import pytest

from scripts import rpc_logs as logs

duckdb = pytest.importorskip("duckdb")
SPLIT = 1700000000


def extract(rows, n=None):
    with duckdb.connect() as db:
        db.execute(
            'create table raw ("timestamp" bigint, container_name varchar, message varchar)'
        )
        db.executemany("insert into raw values (?,?,?)", rows)
        return logs.extract(
            db, SPLIT, len(rows) if n is None else n, ["Front", "mail", "db"]
        )


def test_counts_boundaries_and_ownership():
    result = extract(
        [
            (SPLIT - 601, "db", "fatal"),
            (SPLIT - 600, "FRONT", "error and failure in mail"),
            (SPLIT - 1, "Front", "normal"),
            (SPLIT, "front", None),
            (SPLIT + 1, "mail", "delivery FAILED"),
            (SPLIT + 599, "mail", "sent"),
            (SPLIT + 600, "db", "fatal"),
            (SPLIT - 1, None, "front"),
            (SPLIT, "front-proxy", "front refused"),
            (SPLIT, " mail ", "successful"),
        ]
    )
    assert result == {
        "n": 10,
        "outside": 2,
        "services": {"Front": [[2, 1], [1, 0]], "mail": [[0, 0], [2, 1]]},
        "unmapped": [[1, 0], [2, 1]],
    }


def test_substrings_count_each_line_once():
    terms = [
        "error",
        "exception",
        "failed",
        "failure",
        "panic",
        "fatal",
        "traceback",
        "timeout",
        "timed out",
        "unavailable",
        "refused",
        "invalid",
        "denied",
        "aborted",
        "not found",
    ]
    rows = [(SPLIT, "db", "X" + s.upper() + "X") for s in terms]
    rows.extend([(SPLIT, "db", "TIMED  OUT"), (SPLIT, "db", "timeout timeout")])
    assert extract(rows)["services"] == {"db": [[0, 0], [17, 16]]}


@pytest.mark.parametrize("stamp,n", [(None, 1), (SPLIT * 1000, 1), (SPLIT, 2)])
def test_invalid_time_or_index_count(stamp, n):
    with pytest.raises(ValueError):
        extract([(stamp, "mail", "message")], n)


def test_verification_rejects_text_and_inconsistency(monkeypatch):
    monkeypatch.setattr(logs.s, "N", 1)
    monkeypatch.setattr(logs, "candidates", lambda: ["mail"])
    record = extract([(SPLIT, "mail", "error")])
    obj = {"source": logs.MANIFEST, "observations": {"u001": record}}
    monkeypatch.setattr(logs.h, "get", lambda path: obj)
    monkeypatch.setattr(logs, "DIGEST", logs.h.digest(obj))
    assert logs.verified() == obj["observations"]
    record["message"] = "text"
    with pytest.raises(ValueError):
        logs.validated(obj)
    del record["message"]
    record["n"] += 1
    with pytest.raises(ValueError):
        logs.validated(obj)
    record["outside"] += 1
    with pytest.raises(ValueError):
        logs.verified()
