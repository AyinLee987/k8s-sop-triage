"""Jointly sealed synthetic V4 investigations. Keep full results even when the sensitivity reverses them."""

import json
from pathlib import Path

import pytest
import test_grading_observation as fixtures
from test_feedback_grading_groups import _grade
from test_feedback_pair_inputs import NONE, V1, V2
from test_grading_usage_binding import read
from test_make_grading_packet import write
from test_observation_integrity import completed, observe

from scripts import feedback_pairs as compare
from triage import route_prompt

lab, packet_lab, build, publish = fixtures.lab, fixtures.packet_lab, fixtures.build, fixtures.publish
LEFT, RIGHT = "private-z", "private-a"


def windows():
    empty = observe(home=0)
    unavailable = dict(empty, observation_error="frontend_logs_unavailable")
    invalid = observe(completed("failed"), completed("failed", status=500))
    inconsistent = dict(
        observe(completed("another")), observation_error="inconsistent_frontend_window", resolved=False
    )
    # Invalid records can contain real requests or apparent medians hidden by the renderer.
    assert invalid["requests"] and inconsistent["checkout_p50_ms"] is not None
    order = observe(completed("order"))
    home = observe(home=5)
    return [order, home, order, empty, unavailable, invalid], [order, home, empty, order, invalid, inconsistent]


def example(lab):
    left, right = windows()
    for tag, mode, values in ((LEFT, NONE, left), (RIGHT, V2, right)):
        publish(
            lab,
            tag,
            mode,
            repeats=len(values),
            row=lambda item, v=values: item.update(before=v[item["repeat"] - 1]),
            prior={3: [7]} if mode == V2 else {},
        )
    key = build(lab, f"{RIGHT},{LEFT}", usage=True)
    path = Path(_grade(lab, key))
    grades = read(path)
    for row in grades["runs"]:
        link = key[row["run"]]
        passed = link["repeat"] in ({1, 2} if link["tag"] == LEFT else {2, 3, 4, 5})
        if not passed:
            row["causes"][0].update(mechanism="没定", fate="机制没定")
            row.update({"pass": False, "strict_pass": False, "verdict": "部分"})
    write(path, grades)
    return key, path


def test_discordant_exposure_can_reverse_the_direction_but_never_changes_the_main_report(
    lab, monkeypatch, capsys
):
    key, path = example(lab)
    answers = {lab / link["answer_file"] for link in key.values()}
    opened = Path.open

    def guarded(self, mode="r", *args, **kwargs):
        assert self not in answers and mode in ("r", "rb")
        return opened(self, mode, *args, **kwargs)

    monkeypatch.setattr(Path, "open", guarded)
    primary = compare.analyze(path)
    assert "observations" not in primary and primary["usage"]["retry_pairs"]["right_only"] == 1
    capsys.readouterr()
    compare.main(["--observation-sensitivity", str(path)])
    public = capsys.readouterr().out
    for value in ("private-", "checkout_p50_ms", "home_get_4xx", "sha256", "order-1", "tool_call", "2026-"):
        assert value not in public
    result = json.loads(public)
    view = result.pop("observations")
    assert result == primary and result["events"]["pass"]["net"] == 2
    assert view["states"] == {
        "left": {"usable": 3, "empty": 1, "frontend_logs_unavailable": 1, "invalid_request_complete": 1},
        "right": {"usable": 3, "empty": 1, "invalid_request_complete": 1, "inconsistent_frontend_window": 1},
    }
    assert view["route_counts"] is None
    assert view["summary"]["rematching"] == {
        "both_min": 0,
        "both_max": 3,
        "observed_both": 2,
        "net_min": -1,
        "net_max": 1,
    }
    for field, both in (("summary", 2), ("checkout_p50", 1)):
        counts = view[field]["available"]
        groups = view[field]["by_availability"]
        limits = view[field]["rematching"]
        assert limits["both_min"] <= limits["observed_both"] == both <= limits["both_max"]
        assert limits["net_min"] <= groups["both"]["pass"]["net"] <= limits["net_max"]
        assert counts["both"] == both and counts["left_only"] == counts["right_only"] == 1
        assert counts["neither"] == 4 - both
        assert groups["both"]["questions"] == 1 and groups["both"]["pass"]["net"] == -1
        for name, subset in groups.items():
            assert subset["pairs"] == counts[name]
        for metric in ("left", "right", "net", "both", "left_only", "right_only", "neither"):
            assert (
                sum(subset["pass"][metric] for subset in groups.values()) == primary["events"]["pass"][metric]
            )


@pytest.mark.parametrize("route", [route_prompt.MODE, route_prompt.COMPACT_MODE])
def test_route_available_includes_a_measured_zero_but_never_an_unavailable_count(lab, route):
    for tag, mode, slots in ((LEFT, V1, {1, 2}), (RIGHT, V2, {1, 3})):
        publish(lab, tag, mode, repeats=4, route=(route, lambda row, slots=slots: row["repeat"] in slots))
    key = build(lab, f"{RIGHT},{LEFT}")
    view = compare.analyze(_grade(lab, key), observation_sensitivity=True)["observations"]
    assert view["summary"]["available"]["both"] == view["checkout_p50"]["available"]["both"] == 4
    assert view["summary"]["by_availability"]["left_only"] is None
    assert all(cell["pairs"] == 1 for cell in view["route_counts"]["by_availability"].values())


@pytest.mark.parametrize("bind", [False, True])
def test_no_eligible_pair_is_distinct_from_unbound_input(lab, bind, capsys):
    for tag, mode in ((LEFT, NONE), (RIGHT, V2)):
        publish(lab, tag, mode, row={"before": observe(home=0)})
    key = build(lab, f"{LEFT},{RIGHT}", bind=bind)
    path = _grade(lab, key)
    assert compare.analyze(path)["runs_per_arm"] == 1
    if bind:
        view = compare.analyze(path, observation_sensitivity=True)["observations"]
        for field in ("summary", "checkout_p50"):
            assert view[field]["rematching"]["net_min"] is view[field]["rematching"]["net_max"] is None
            assert view[field]["by_availability"]["both"] is None
            assert view[field]["by_availability"]["neither"]["pairs"] == 1
    else:
        capsys.readouterr()
        with pytest.raises(SystemExit) as error:
            compare.main([path, "--observation-sensitivity"])
        streams = capsys.readouterr()
        assert error.value.code == 2 and not streams.out and "--bind-observation" in streams.err
        assert LEFT not in streams.err and RIGHT not in streams.err
