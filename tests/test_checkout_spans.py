"""The same RPCs have distinct application and OpenTelemetry boundaries."""

import pytest

from experiments.business import checkout_spans as lab


def _row():
    # Marker observations, then the Convert and Charge SDK spans in call order.
    return [0, 3, 4, 7, 8, 11, 12, 15, 16, 1, 2, 5, 6, 9, 10, 13, 14]


def _delay(point, ns):
    row = _row()
    return [t + (ns if t > row[point] else 0) for t in row]


@pytest.mark.parametrize("point", range(17))
def test_each_possible_pause_preserves_both_boundary_identities(point):
    row = _delay(point, 50_000_000)
    obs = lab.compare(row)
    assert obs["marker_gap_ns"] == obs["sdk_gap_ns"] + obs["conversion_tail_ns"] + obs["charge_lead_ns"]
    assert (
        obs["sdk_client_ns"]
        == obs["marker_client_ns"] + obs["after_conversion_client_ns"] + obs["before_charge_client_ns"]
    )
    assert obs["marker_gap_ns"] == row[5] - row[2]
    assert obs["marker_client_ns"] == row[4] - row[3]
    assert obs["sdk_gap_ns"] == row[14] - row[11]
    assert obs["sdk_client_ns"] == row[13] - row[12]


@pytest.mark.parametrize("tick", range(16))
def test_out_of_order_cross_instrumentation_pairs_are_rejected(tick):
    row = _row()
    i, j = row.index(tick), row.index(tick + 1)
    row[i], row[j] = row[j], row[i]
    with pytest.raises(ValueError):
        lab.compare(row)


@pytest.mark.parametrize(
    "bad", [None, [], [0] * 16, [0] * 18, [True] * 17, [1.0] * 17, [-1] * 17, [5_000_000_000] * 17]
)
def test_reject_bad_offsets(bad):
    with pytest.raises(ValueError):
        lab.compare(bad)


@pytest.mark.parametrize(
    "point,outer,inner", [(2, 5, 0), (3, 0, 0), (4, 0, 5), (5, 0, 0), (12, 0, 5), (14, 5, 0)]
)
def test_marker_and_span_disagreement_is_measured_even_in_control(point, outer, inner):
    summary = lab.summarize([_delay(point, 30_000_000)] * 25)
    for group in summary.values():
        assert group["different_gap_bucket"] == outer
        assert group["different_client_bucket"] == inner


def test_equal_readings_do_not_create_a_difference():
    assert set(lab.compare([0] * 17).values()) == {0}
    with pytest.raises(ValueError):
        lab.summarize([[0] * 17] * 24)


def test_missing_source_is_not_an_observation(tmp_path, capsys):
    with pytest.raises(SystemExit) as err:
        lab.main(["--source", str(tmp_path)])
    assert err.value.code == 2
    out = capsys.readouterr()
    assert not out.out and str(tmp_path) not in out.err
