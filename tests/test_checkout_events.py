"""SDK events must stay on their own clocks. Laboratory markers are for scoring."""

from itertools import product

import pytest

from experiments.business import checkout_events as lab
from triage.checkout_bounds import GapBounds
from triage.checkout_events import intervals


def _input(fx=100, pay=200, client=300):
    return {
        "conversion_client": (client, client + 10),
        "conversion_server": (fx, fx + 8),
        "charge_client": (client + 18, client + 26),
        "charge_server": (pay, pay + 5),
        "conversion_ready_ns": fx + 4,
        "checkout_converted_ns": client + 12,
        "checkout_charging_ns": client + 15,
        "charge_received_ns": pay + 1,
    }


def test_three_independent_clock_origins_preserve_every_partial_case():
    fields = list(_input())[4:]
    for mask in product((False, True), repeat=4):
        missing = {k: None for k, absent in zip(fields, mask, strict=True) if absent}
        expected = intervals(**{**_input(), **missing})
        for origins in product((0, 10**12, 10**18), repeat=3):
            assert intervals(**{**_input(*origins), **missing}) == expected
    full = intervals(**_input())
    assert full.conversion_to_charge == GapBounds(13, 18)
    assert full.between_clients == GapBounds(3, 3)


@pytest.mark.parametrize("field", _input())
@pytest.mark.parametrize("bad", [False, -1, "123", 1.25, [], {}, 2**63, (4, 3), (0, False), (0, 2**63)])
def test_malformed_clock_readings(field, bad):
    with pytest.raises(ValueError):
        intervals(**{**_input(), field: bad})


@pytest.mark.parametrize(
    "field,bad",
    [
        ("conversion_ready_ns", 99),
        ("conversion_ready_ns", 109),
        ("charge_received_ns", 199),
        ("charge_received_ns", 206),
        ("checkout_converted_ns", 309),
        ("checkout_converted_ns", 316),
        ("checkout_charging_ns", 319),
        ("checkout_charging_ns", 311),
        ("conversion_server", (100, 111)),
        ("charge_server", (200, 209)),
        ("conversion_client", (300, 319)),
        ("charge_client", (309, 326)),
    ],
)
def test_events_must_fit_their_enclosures(field, bad):
    with pytest.raises(ValueError):
        intervals(**{**_input(), field: bad})


def _points():
    return [
        x * 1_000_000 for x in [0, 1, 2, 53, 53, 55, 56, 57, 60, 0, 1, 52, 53, 53, 55, 56, 57, 2, 53, 53, 55]
    ]


def test_trace_only_reader_stays_separate_from_independent_lab_score():
    row = _points()
    assert lab.review(row[9:], "both") == ((False, "correct"), (False, "keep"))
    with pytest.raises(ValueError):
        lab.review(row, "both")
    assert lab.summarize([row] * 25)["both"]["wrong_correct"] == 25
    # A timing disagreement cannot pass the laboratory verification.
    row[2] += 1
    assert lab.review(row[9:], "both") == ((False, "correct"), (False, "keep"))
    with pytest.raises(ValueError):
        lab.summarize([row] * 25)


def test_omitted_markers_are_not_read_or_assumed_zero():
    trace = _points()[9:]
    trace[8:] = [None] * 4
    assert lab.review(trace, "both") == lab.review(trace, "sdk") == ((False, "hold"), (False, "keep"))
    trace[8:] = [False] * 4
    assert lab.review(trace, "sdk")[0] == (False, "hold")
    with pytest.raises(ValueError):
        lab.review(trace, "both")


def test_shifted_server_clock_can_change_a_printed_claim_but_not_the_conclusion():
    trace = _points()[9:]
    for i in [5, 6, 11]:
        trace[i] += 100_000_000
    assert lab.review(trace, "both") == ((True, "keep"), (False, "keep"))


def test_missing_source_or_incomplete_panel(tmp_path, capsys):
    with pytest.raises(ValueError):
        lab.summarize([_points()] * 24)
    with pytest.raises(SystemExit) as err:
        lab.main(["--source", str(tmp_path)])
    assert err.value.code == 2
    out = capsys.readouterr()
    assert not out.out and str(tmp_path) not in out.err
