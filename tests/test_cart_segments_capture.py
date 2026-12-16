"""Synthetic protocol and sandbox checks. No dotnet installation or source checkout needed."""

import json
from copy import deepcopy
from pathlib import Path

import pytest

from experiments.business import cart_segments_capture as capture


@pytest.fixture
def rows():
    # Absolute gate release times on the synthetic clock, including coincident events.
    releases = (
        (400, 400, 400),
        (0, 400, 400),
        (0, 0, 400),
        (200, 400, 400),
        (200, 200, 400),
        (0, 200, 400),
        (137, 400, 400),
        (0, 319, 400),
        (0, 0, 0),
    )
    baseline = [
        {
            "request": f"S{i:02d}",
            "outer": [0, end],
            "caller": [0, start],
            "store": [start, end],
            "read": [start, middle],
            "write": [middle, end],
            "reads": 1,
            "writes": 1,
            "commits": 1,
            "before": 2,
            "after": 4,
            "sequence": "RW",
        }
        for i, (start, middle, end) in enumerate(releases, 1)
    ]
    return baseline + [
        dict(baseline[5], request="G01", write=[400, 400]),
        dict(baseline[2], request="G02", write=[400, 400]),
        dict(baseline[5], request="G03", write=[300, 400]),
    ]


def encode(rows):
    return b"CART_SEGMENTS=" + json.dumps({"rows": rows}).encode("ascii") + b"\r\n"


def test_all_nine_segments_and_zero_control_survive(rows):
    observed = capture.validate(encode(rows))
    assert observed == rows and observed[8]["store"] == [0, 0]
    assert len({tuple(row["outer"]) for row in observed[:8]}) == 1
    assert all(row["read"][1] == row["write"][0] for row in observed[:9])


@pytest.mark.parametrize(
    "index,reference,gap,write_ms",
    [(9, 5, 200, 0), (10, 2, 400, 0), (11, 5, 100, 100)],
)
def test_gaps_are_visible_only_in_the_write_boundary(rows, index, reference, gap, write_ms):
    observed = capture.validate(encode(rows))
    control, challenge = observed[reference], observed[index]
    assert {key for key in control if control[key] != challenge[key]} == {"request", "write"}
    assert control.keys() == challenge.keys()
    assert challenge["write"][0] - challenge["read"][1] == gap
    assert challenge["write"][1] - challenge["write"][0] == write_ms
    # Substituting the no-gap write interval preserves total/store/read but must fail validation.
    rows[index]["write"] = rows[reference]["write"]
    with pytest.raises(ValueError, match="inconsistent cart segment observation"):
        capture.validate(encode(rows))


def test_challenge_coverage_and_no_private_labels(rows):
    swapped = deepcopy(rows)
    swapped[9], swapped[11] = swapped[11], swapped[9]
    hidden = deepcopy(rows)
    hidden[11]["gap"] = 100
    for bad in (rows[:9], rows[:11] + rows[9:10], swapped, hidden):
        with pytest.raises(ValueError):
            capture.validate(encode(bad))


@pytest.mark.parametrize(
    "field,value",
    [
        ("request", "S02"),
        ("outer", [0, 399]),
        ("caller", [0, 201]),
        ("store", [200, 400.0]),
        ("read", [199, 400]),
        ("write", [399, 400]),
        ("reads", True),
        ("writes", 2),
        ("commits", 0),
        ("before", 0),
        ("after", 2),
        ("sequence", "WR"),
        ("detail", "untrusted-output"),
    ],
)
def test_wrong_scope_types_sequence_or_units_invalidates_entire_batch(rows, field, value):
    rows[3][field] = value
    with pytest.raises(ValueError, match="inconsistent cart segment observation"):
        capture.validate(encode(rows))


def test_rejects_ambiguous_misordered_or_incomplete_protocol(rows):
    wire = encode(rows)
    shifted = deepcopy(rows)
    shifted[6]["read"] = [137, 399]
    shifted[6]["write"] = [399, 400]
    for bad in (
        b"",
        wire + wire,
        b"extra\n" + wire,
        wire.replace(b"CART_SEGMENTS=", b""),
        wire.replace(b'"reads": 1', b'"reads": 1, "reads": 1', 1),
        wire.replace(b'"rows":', b'"unknown": true, "rows":', 1),
        encode(rows[:-1]),
        encode(rows + rows[:1]),
        encode(rows[::-1]),
        encode(shifted),
    ):
        with pytest.raises(ValueError):
            capture.validate(bad)


@pytest.mark.parametrize("incomplete", [False, True])
def test_only_temporary_entry_point_changes_and_cleanup_always_runs(monkeypatch, tmp_path, rows, incomplete):
    roots = []

    def fake_copy(root, source):
        assert source == tmp_path.resolve() and root != source and not root.exists()
        roots.append(root)
        cart = root / capture.upstream.CART
        cart.mkdir(parents=True)
        (cart / "Program.cs").write_bytes(b"temporary entry")
        (cart / "RedisCartStore.cs").write_bytes(b"untouched")

    def run_checks(root):
        assert root == roots[-1]
        cart = root / capture.upstream.CART
        template = Path(capture.__file__).parent / "overlay" / "CartSegments.cs"
        assert (cart / "Program.cs").read_bytes() == template.read_bytes()
        assert (cart / "RedisCartStore.cs").read_bytes() == b"untouched"
        return encode(rows[:-1] if incomplete else rows)

    monkeypatch.setattr(capture.upstream, "copy_sources", fake_copy)
    monkeypatch.setattr(capture.cart_ordering, "run_checks", run_checks)
    if incomplete:
        with pytest.raises(ValueError):
            capture.capture(tmp_path)
    else:
        assert capture.capture(tmp_path) == capture.capture(tmp_path) == rows
        assert len(set(roots)) == 2
    assert roots and all(not root.exists() for root in roots)
    assert not list(tmp_path.iterdir())
