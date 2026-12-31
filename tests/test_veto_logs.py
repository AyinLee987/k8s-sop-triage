"""R340. Only synthetic inventories, indexes and logs."""

import pytest

from scripts import veto_logs as v

EPOCH = 1700000000


def test_inventory_cross_checks_both_pins_and_forbids_duplicates(monkeypatch):
    def row(name, size):
        return {
            "rfilename": name,
            "size": size,
            "lfs": {"size": size, "sha256": "a" * 64},
        }

    case = "re2ob_case_1/logs.parquet"
    index = {
        "siblings": [
            row("cases.parquet", 1),
            row(case, 29017402),
            row("re2ob_case_1/traces.parquet", 100),
            row("re3ob_case_1/logs.parquet", 1),
        ]
    }
    expected = {"cases.parquet": [1, "a" * 64], case: [29017402, "a" * 64]}
    original = {"cases.parquet": expected["cases.parquet"]}
    monkeypatch.setattr(v.q, "N", 1)
    monkeypatch.setattr(v, "MANIFEST", v.h.digest(expected))
    monkeypatch.setattr(v.q, "inventory", lambda _: original)
    monkeypatch.setattr(v.logs, "inventory", lambda _: expected)
    assert v.inventory(index) == expected
    index["siblings"].append(row(case, 29017402))
    with pytest.raises(ValueError):
        v.inventory(index)
    index["siblings"].pop()
    original["cases.parquet"] = [1, "b" * 64]
    with pytest.raises(ValueError):
        v.inventory(index)


def test_sorted_seed_and_label_free_projection(tmp_path, monkeypatch):
    duckdb = pytest.importorskip("duckdb")
    monkeypatch.setattr(v.q, "N", 5)
    idx = tmp_path / "index.parquet"
    with duckdb.connect() as db:
        db.execute(
            'create table idx ("case" varchar, dataset varchar, inject_time bigint, n_logs int)'
        )
        db.executemany(
            "insert into idx values (?,?,?,?)",
            [(f"case-{i}", "RE2-OB", EPOCH + i, 10 + i) for i in [1, 4, 0, 2, 3]]
            + [("other", "RE3-OB", EPOCH, 1)],
        )
        db.table("idx").write_parquet(str(idx))
        assert v.order(db, idx) == {
            f"q{i:03d}": (f"case-{n}", EPOCH + n, 10 + n)
            for i, n in enumerate([4, 0, 3, 2, 1], 1)
        }


def test_build_windows_exact_ownership_and_no_text(tmp_path, monkeypatch):
    duckdb = pytest.importorskip("duckdb")
    if duckdb.__version__ != "1.4.3":
        pytest.skip("rebuild pins DuckDB")

    def export(db, name):
        path = tmp_path / (name + ".parquet")
        db.table(name).write_parquet(str(path))
        return path.read_bytes()

    with duckdb.connect() as db:
        db.execute(
            'create table idx ("case" varchar, dataset varchar, inject_time bigint, n_logs int)'
        )
        db.execute("insert into idx values ('x','RE2-OB',?,6)", [EPOCH])
        db.execute(
            'create table logrows ("timestamp" bigint, container_name varchar, message varchar)'
        )
        db.executemany(
            "insert into logrows values (?,?,?)",
            [
                (EPOCH - 601, "mail", "error"),
                (EPOCH - 600, "MAIL", "error error"),
                (EPOCH, "mail", None),
                (EPOCH + 1, "mail-other", "failure in mail"),
                (EPOCH + 599, "web", "Timed OUT"),
                (EPOCH + 600, "web", "error"),
            ],
        )
        files = {
            "cases.parquet": export(db, "idx"),
            "x/logs.parquet": export(db, "logrows"),
        }

    class Reader:
        def __init__(self):
            self.files = files

        def parquet(self, key):
            return self.files[key]

    monkeypatch.setattr(v.q, "N", 1)
    monkeypatch.setattr(
        v.logs, "candidates", lambda: ["mail", "web", *[f"s{i}" for i in range(14)]]
    )
    obj = v.build(Reader())
    monkeypatch.setattr(v, "DIGEST", v.h.digest(obj))
    monkeypatch.setattr(v.h, "get", lambda _: obj)
    row = v.verified()["q001"]
    assert row == {
        "n": 6,
        "outside": 2,
        "services": {"mail": [[1, 1], [1, 0]], "web": [[0, 0], [1, 1]]},
        "unmapped": [[0, 0], [1, 1]],
    }
    row["outside"] = 1
    with pytest.raises(ValueError):
        v.validated(obj)
    with pytest.raises(ValueError):
        v.verified()


@pytest.mark.parametrize(
    "timestamp,n,column",
    [(EPOCH * 1000, 1, "message"), (EPOCH, 2, "message"), (EPOCH, 1, "msg")],
)
def test_schema_unit_or_n_logs_mismatch(timestamp, n, column):
    duckdb = pytest.importorskip("duckdb")
    with duckdb.connect() as db:
        db.execute(
            f'create table raw ("timestamp" bigint, container_name varchar, {column} varchar)'
        )
        db.execute("insert into raw values (?, 'mail', 'failed')", [timestamp])
        with pytest.raises(ValueError):
            v.extract(db, EPOCH, n, ["mail"])
