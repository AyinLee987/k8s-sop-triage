import json
from types import SimpleNamespace

import pytest

from scripts import method_sample as s


def test_manifest_changed_is_not_permitted(monkeypatch):
    obj = {
        "sha": s.REV,
        "siblings": [
            {"rfilename": "cases.parquet", "size": 1, "lfs": {"size": 1, "sha256": "a"}}
        ],
    }
    monkeypatch.setattr(s, "N", 0)
    monkeypatch.setattr(s, "MANIFEST", s.h.digest({"cases.parquet": [1, "a"]}))
    assert s.inventory(obj) == {"cases.parquet": [1, "a"]}
    for val in ("size", "sha256"):
        data = json.loads(json.dumps(obj))
        data["siblings"][0]["lfs"][val] = 2
        with pytest.raises(ValueError):
            s.inventory(data)


def test_bad_revision_not_used(monkeypatch):
    reader = s.Reader.__new__(s.Reader)
    reader.files = {"x": [3, "wrong"]}
    monkeypatch.setattr(reader, "get", lambda *args: b"abc")
    with pytest.raises(ValueError):
        reader.parquet("x")
    with pytest.raises(ValueError):
        s.inventory({"sha": "other"})


@pytest.fixture
def db():
    duckdb = pytest.importorskip("duckdb")
    with duckdb.connect() as d:
        yield d


@pytest.mark.parametrize("missing", ["time", "dur", "status", "front", "neither"])
def test_missing_time_columns_windows_and_null_codes(db, missing):
    fields = {
        "traceID": "'t'",
        "spanID": "n::varchar",
        "parentSpanID": "NULL::varchar",
        "operationName": "'demo.A/Call'",
        "serviceName": "'abc'",
        "startTime": "n*1000000",
        "duration": "5",
        "statusCode": "if(n=1, NULL, 0)",
    }
    for label, name in (
        ("time", "startTime"),
        ("dur", "duration"),
        ("status", "statusCode"),
    ):
        if missing == label:
            del fields[name]
    sql = ",".join(x + " AS " + k for k, x in fields.items())
    db.execute(f"CREATE VIEW raw AS SELECT {sql} FROM range(2) data(n)")
    sample = s.extract(db, 0 if missing == "front" else 1, 2)
    if missing == "time":
        assert sample["status"] is None
    elif missing == "front":
        assert sample["status"] == [[0, 0], [2, 1]]
    elif missing == "status":
        assert sample["status"] == [[1, 1], [1, 1]]
    else:
        assert sample["status"] == [[1, 0], [1, 1]]
    assert (sample["pairs"] is not None) == (missing in ("status", "neither"))


def test_missing_cases_remain_in_denominator(monkeypatch):
    monkeypatch.setattr(s, "N", 1)
    packet = {
        "source": s.MANIFEST,
        "observations": {
            "u001": {"n": 2, "status": None, "missing": ["startTime"], "pairs": None}
        },
    }
    assert len(s.validated(packet)) == 1
    packet["observations"].clear()
    with pytest.raises(ValueError):
        s.validated(packet)


def test_blind_index_does_not_read_service_and_fault(monkeypatch):
    monkeypatch.setattr(s, "N", 1)

    def query(sql, paths):
        assert "fault" not in sql and "root_cause" not in sql
        return SimpleNamespace(fetchall=lambda: [("id", 3, 5)])

    assert s.order(SimpleNamespace(execute=query), "p") == {"u001": ("id", 3, 5)}
