from datetime import datetime, timedelta, timezone

import pytest

from scripts import incident_window as w


def time_text(seconds):
    return datetime.fromtimestamp(seconds, timezone(timedelta(hours=8))).isoformat()


@pytest.mark.parametrize(
    "t,end",
    [
        (2, None),
        (5, [5000000, 5000000]),
        (7, [5000000, 7000000]),
        (11, [5000000, 10000000]),
    ],
)
def test_window(t, end):
    task = {
        "alert_window": {"start": time_text(5), "end": time_text(10)},
        "alert_trigger_time": time_text(t),
    }
    assert w.windows(task) == {"trigger": end, "full": [5000000, 10000000]}


def test_no_local_default_on_missing_offset():
    with pytest.raises(ValueError):
        w.micros("2026-01-01 00:00:00")


def test_no_missing_files_or_empty_range(tmp_path):
    assert w.observe(None, tmp_path, None) is None
    assert w.observe(None, tmp_path, [10, 20]) is None
    assert w.read_case(None, tmp_path) == {
        "files": {},
        "alert": [],
        "windows": {},
        "pages": {},
    }


def test_fixed_sample(monkeypatch):
    x = {
        f"t{k:03}": f"F{k}-{'redisUnavailable' if k <= 4 else 'other'}.id"
        for k in range(1, 104)
    }
    with pytest.raises(ValueError):
        w.sample({"task_to_case_id": x})
    expected = b"t001 t002 t003 t004 t074 t050 t101 t072 t020 t027 t071 t098"
    monkeypatch.setattr(w, "ORDER", w.hashed(expected))
    assert w.sample({"task_to_case_id": x})[:4] == ["t001", "t002", "t003", "t004"]
    x["t004"] = "F4-unknown.id"
    with pytest.raises(ValueError):
        w.sample({"task_to_case_id": x})


def test_duckdb_filters_raw_observations(tmp_path):
    duckdb = pytest.importorskip("duckdb")
    with duckdb.connect() as db:
        db.execute(
            """copy (select * from (values (10,'one','svc',1.0),(20,'two','svc',0.0),
            (21,'later','x',1.0),(15,'notfinite','x',CAST('NaN' AS DOUBLE))) as m(time,entity_name,service,value))
            to ? (format parquet)""",
            [str(tmp_path / "metrics.parquet")],
        )
        db.execute(
            """copy (select * from (values
            ('a','1','','one','9000','10000','1000'),
            ('a','2','1','trace','10000','20000','10000'),
            ('a','3','1','late','12000','20001','8001'),
            ('b','2','1','svc','14500','16000','1500'),
            ('b','3','2','bad','16001','16000','-1'),
            ('b','4','2','bad','n/a','16000','-1')
            ) as t(traceId,spanId,parentSpanId,serviceName,startTime,endTime,duration))
            to ? (format parquet)""",
            [str(tmp_path / "traces.parquet")],
        )
        assert w.observe(db, tmp_path, [10, 20]) == {
            "metrics": 2,
            "spans": 3,
            "entities": ["one", "two"],
            "tags": ["svc"],
            "traced": ["one", "svc", "trace"],
            "edges": [["one", "trace"]],
            "both": ["one", "svc"],
            "trace_only": ["trace"],
        }
        late = w.observe(db, tmp_path, [40, 50])
        assert late["metrics"] == late["spans"] == 0 and late["edges"] == []
