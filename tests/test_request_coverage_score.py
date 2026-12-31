import pytest

from scripts import request_coverage_score as s


def test_candidate_requires_manual_join_before_claiming_results():
    cases = s.source.verified()
    cases["FL01"]["services"]["currencyservice"]["literal"]["occurrences"] = 1
    with pytest.raises(ValueError, match="individual downstream"):
        s.score(cases, s.labels())


def test_route_controls_require_both_in_same_scene():
    def row(**counts):
        return {"pairs": {"raw": counts}}

    values = s.controls(
        [row(cart_slow=1), row(cart_fast=1), row(cart_slow=3, cart_fast=2)]
    )
    assert values["cart"] == [1, 3, 2]


def test_timing_is_possible_without_propagation():
    stats = s.verified()
    assert stats["all"]["raw_total"] == stats["all"]["clean_total"] == [2416, 2477]
    assert stats["all"]["kept_total"] == [0, 0]
    assert stats["missing_front"] == 0 and stats["initial_pages"] == 6
    assert stats["other_logs"]["body"] == 243
    assert stats["downstream_id_hits"] == 0
    group = stats["groups"]["target_downstream"]
    assert group["states"]["cut"] == {"body": 4, "none": 3}
    assert group["states"]["shown"] == {"body": 7}
    assert group["counts"]["slow_completed"] == 6
    assert group["pair_rows"]["slow"]["completed"] == 185
    assert group["pair_rows"]["slow"]["whole"] == 180
    assert stats["groups"]["target_front"]["counts"]["rows"] == 1
    assert stats["groups"]["control"]["counts"]["rows"] == 232
    assert stats["groups"]["control"]["counts"]["slow_completed"] == 14
    assert stats["targets"]["FL01"]["slow"]["outside"] == 3
    assert stats["targets"]["FL04"]["slow"]["whole"] == 44
