import pytest

from scripts import path_pairs as p


@pytest.fixture
def db():
    duckdb = pytest.importorskip("duckdb")
    with duckdb.connect() as conn:
        conn.execute("""create table raw (traceID varchar, spanID varchar, parentSpanID varchar,
          serviceName varchar, operationName varchar,duration bigint,startTime bigint)""")
        yield conn


def sample(db, rows):
    db.executemany("insert into raw values (?,?,?,?,?,?,?)", rows)
    win = p.prepare(db, 600)
    entry = {"windows": win, **{m: p.aggregate(db, m == "literal") for m in p.MODES}}
    p.validate(entry, {"spans": [w[1] for w in win]})
    return entry


A = ("t", "p", None, "frontendservice", "demo.F/Read", 110, 0)
Z = ("t", "k", "p", "data", "/demo.F/Read", 120, 10)
OTHER = ("x", "z", None, "store", "no", 3, 600000000)


def test_negative_difference_kept_and_windows_half_open(db):
    rec = sample(
        db,
        [
            A,
            Z,
            OTHER,
            ("t", "later", *Z[2:-1], 1199999999),
            ("x", "q", "z", "data", "demo.F/Read", 8, 1200000000),
        ],
    )
    assert rec["windows"] == [[0, 2, 0, 0], [1, 2, 0, 1]]
    assert rec["normalized"]["pairs"] == [
        [0, "frontend", "data", "demo.F/Read", 1, 110, 120, -10, 1]
    ]
    assert rec["literal"]["pairs"] == []


@pytest.mark.parametrize(
    "broken",
    [
        ("u", "k", "p", "data", "demo.F/Read", 20, 2),
        ("t", "k", "p", "data", "demo.F/Read", 20, 600000000),
        ("t", "k", "p", "data", "other.F/Read", 20, 2),
        ("t", "k", "p", "frontend", "demo.F/Read", 20, 2),
        ("t", "k", None, "data", "demo.F/Read", 20, 2),
        ("t", "k", "p", "data", "demo.F/Read", -1, 2),
    ],
)
def test_unmatched_do_not_pair(db, broken):
    assert not sample(db, [A, broken, OTHER])["normalized"]["pairs"]


def test_reject_duplicated_parent_and_ambiguous_children(db):
    rows = [
        A,
        Z,
        ("t", "j", *Z[2:]),
        OTHER,
        ("u", *A[1:]),
        ("u", *A[1:]),
        ("u", *Z[1:]),
    ]
    rec = sample(db, rows)
    assert rec["normalized"]["pairs"] == []
    assert rec["normalized"]["candidates"] == [[0, 2, 2]]
    assert rec["windows"][0][2] == 2


def test_difference_of_medians_is_not_median_of_differences(db):
    rows = [OTHER]
    for t, (x, y) in enumerate([(100, 90), (50, 2), (25, 24)]):
        rows.extend([(str(t), *A[1:5], x, 0), (str(t), *Z[1:4], A[4], y, 1)])
    rec = sample(db, rows)
    assert rec["literal"]["pairs"] == rec["normalized"]["pairs"]
    assert rec["normalized"]["pairs"][0][4:] == [3, 50, 24, 10, 0]
