import pytest

from scripts import target_picks as p


@pytest.mark.parametrize(
    "a,b,good",
    [
        ([30, 0], [30, 3], True),
        ([30, 0], [31, 3], False),
        ([30, 0], [29, 16], False),
        ([29, 0], [50, 12], False),
        ([40, 4], [30, 6], True),
        ([40, None], [30, 6], False),
        (None, [40, 10], False),
    ],
)
def test_gate(a, b, good):
    assert p.rose(a, b) == good


def line(svc="a", op="srv.B/Call", n=5):
    return [svc, op, [40, 0, None], [40, n, None], 1]


def test_same_target_different_caller_tie():
    item = p.select([line(), line("c")], ["a", "b", "c"])
    assert item["relation"] == "different"
    assert item["max_indices"] == [0, 1]
    assert item["choices"]["increase"] == "b"
    assert item["choices"]["error_emitter"] is None
    assert item["exposed"] == ["b"]


def test_unusable_root_rows_do_not_create_fallback():
    item = p.select([line(op="home", n=11), line(op="a/Do"), line()], ["a", "b"])
    assert item["relation"] == "unmapped"
    assert item["choices"]["operation"] is None
    assert item["choices"]["gated"] is None
    assert item["choices"]["gated_emitter"] == "a"
    assert item["choices"]["increase"] is None
    assert item["choices"]["frequent"] is None


def test_a_later_row_can_change_the_target():
    item = p.select([line("a", "a/Root", 0), line()], ["a", "b"])
    assert item["choices"]["increase"] == "b"
    assert item["choices"]["operation"] == "a"
    assert item["max_indices"] == [1]
    assert item["relation"] == "same"
    assert item["gate"] is False


def test_record_preserves_missing_status():
    values = p.records(
        [
            {
                "service": "a",
                "operation": "b/test",
                "before": {"requests": 40},
                "after": None,
                "change": 2,
            }
        ]
    )
    assert values == [["a", "b/test", [40, None, None], None, 2]]
    assert p.select(values, ["a", "b"])["max_indices"] == []
