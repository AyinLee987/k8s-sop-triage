"""Independent samples verify the integer cutoffs; CI never imports Locust."""

import json
from itertools import combinations_with_replacement

import pytest
from test_cart_followup import failed, logs, record
from test_locust_pages import marked, query

from experiments.business.locust_replay import DURATIONS, EXPECTED, samples
from scripts.trajectory_review import prepare
from triage import locust_review
from triage.locust_bounds import assignments, success_floor_us
from triage.trajectory import review

FIELDS = ("n", "failures", "avg", "min", "max", "med")
GET = dict(zip(FIELDS, EXPECTED["get"]))
POST = dict(zip(FIELDS, EXPECTED["post"]))


def _table(values, failures):
    # Below 100, Locust bins to the nearest whole millisecond. The median
    # is the lower middle bucket, clamped to the actual min and max.
    ordered = sorted(values)
    cell = ordered[(len(values) - 1) // 2]
    assert cell < 100
    bucket = min(max(round(cell), ordered[0]), ordered[-1])
    return [
        len(values),
        failures,
        int(sum(values) / len(values)),
        int(min(values)),
        int(max(values)),
        int(bucket),
    ]


def test_two_different_assignments_keep_means_extremes_medians_and_totals_unchanged():
    checked = assignments(DURATIONS, GET, POST)
    assert [checked[k] for k in ("all", "max_pass", "mean_pass", "median_pass")] == [126, 21, 3, 2]
    assert checked["get_failure_cap_us"] == 83_123_000
    assert checked["post_failure_cap_us"] == 61_790_500
    for i, swap in enumerate((False, True)):
        lines, rows = samples(swap)
        assert lines == checked["post_candidates"][i]
        for method, data in rows.items():
            times = [ms for ms, _ in data]
            failures = [ms for ms, err in data if err]
            lower = [ms for line, ms in DURATIONS.items() if (line in lines) == (method == "POST")]
            assert len(failures) == len(lower)
            assert all(ms >= lo for ms, lo in zip(failures, lower))
            assert _table(times, len(failures)) == EXPECTED[method.lower()]
            assert sum(times) == (85250 if method == "GET" else 64300)
            if method == "GET":
                assert _table(times[:-1], len(failures)) == EXPECTED["get_early"]


def test_strict_upper_ends_and_separate_timing_assumptions():
    assert assignments(DURATIONS, GET, POST, redirect_us=3999)["median_pass"] == 2
    assert assignments(DURATIONS, GET, POST, redirect_us=4000)["max_pass"] == 0
    assert assignments(DURATIONS, GET, POST, tolerance_us=19166)["median_pass"] == 2
    assert assignments(DURATIONS, GET, POST, tolerance_us=19167)["median_pass"] == 3
    assert success_floor_us(GET) == 2_193_000 and success_floor_us(POST) == 2_669_500


def test_actual_assignments_survive_even_at_half_ms_and_median_boundaries():
    # A false negative here would exclude the sample that *generated* the table.
    marker = 0
    for n in (3, 4, 5, 6):
        for values in combinations_with_replacement((1.0, 1.5, 2.5, 4.875, 9.5, 16.25), n):
            for cut in (1, n - 1):
                row = dict(zip(FIELDS, _table(values, cut)))
                # The final failure's lower bound can be a lot smaller than its full time.
                lows = [int(x) for x in values[-cut:]]
                lows[-1] = 0
                observed = {1: 10, **{i + 2: v for i, v in enumerate(lows)}}
                get = {"n": 3, "failures": 1, "avg": 10, "min": 10, "max": 10, "med": 10}
                result = assignments(observed, get, row)
                assert list(observed)[1:] in result["post_candidates"]
                marker += 1
    assert marker > 1500


@pytest.mark.parametrize(
    "row",
    [
        {"med": 100},
        {"n": 0},
        {"min": -2},
        {"avg": True},
        {"max": 3},
        {"failures": 5.0},
        {"failures": 0},
    ],
)
def test_unsupported_timing_table_cannot_zero_the_solution_count(row):
    with pytest.raises(ValueError):
        assignments(DURATIONS, GET | row, POST)


def test_capped_enumeration_and_type_checks():
    for inputs in (
        {},
        {**DURATIONS, 22: True},
        {**DURATIONS, 23: -1},
        {**DURATIONS, 1: 10},
        dict.fromkeys(range(1, 18), 100),
    ):
        with pytest.raises(ValueError):
            assignments(inputs, GET, POST)
    with pytest.raises(ValueError):
        assignments(DURATIONS, GET, POST, tolerance_us=-1)


def _record(delta=1, *, same=False):
    cart = logs(
        *(failed(delta * i, key=f"private{i}", user="same" if same else f"user-{i}", ms=12) for i in range(3))
    )
    return record([query(marked())], [cart])


def test_only_the_single_visible_burst_generates_a_conditional_comparison(tmp_path):
    raw = _record()
    note = locust_review.inspect(raw, review(raw))
    assert note["request_linked"] is False and note["group"]["call"] == 2
    (check,) = note["tests"]
    assert check["all"] == 3 and check["visible_from"] == 3
    assert "private" not in json.dumps(note)
    for other in (_record(delta=1_000_001), _record(same=True)):
        view = locust_review.inspect(other, review(other))
        assert view["group"] is None and view["tests"] == [] and view["tables"]
    src, out = tmp_path / "incident.json", tmp_path / "out"
    src.write_text(json.dumps(raw), encoding="utf8")
    result = prepare(src, out)
    assert result["locust_notes"] == 1 and result["baseline_edits"] == 0
    md = (out / "local" / "locust.md").read_text(encoding="utf8")
    for text in ("不能据此认定同批", "第 4、5 行", "累计表", "跳转", "不可相加"):
        assert text in md
    assert all(token not in md for token in ["private", "user-", "loadgenerator-test-pod"])
    (packet,) = list((out / "packets").iterdir())
    assert "post_candidates" not in packet.read_text(encoding="utf8")


def test_find_first_common_page_despite_earlier_subsets_and_incomplete_unrelated_checkouts():
    from test_cart_followup import event

    a, b, c = (failed(i, key=f"k{i}", user=f"u{i}", ms=12) for i in range(3))
    table = query(marked())
    incomplete = logs(event(0, "request started"))
    for first, second, call in ((logs(a), logs(b, c, a), 3), (logs(c, b, a), logs(a), 2)):
        raw = record([table], [first], [second], [incomplete], [logs(a, b, c)])
        note = locust_review.inspect(raw, review(raw))
        assert note["group"] == {
            "call": call,
            "visible_from": call + 1,
            "durations": [[1, 12], [2, 12], [3, 12]],
        }
        assert note["tests"][0]["visible_from"] == call + 1
    for pages in (
        [logs(a), logs(b, c)],
        [logs(a, b, c), logs({**a, "session": "other"})],
        [logs(a, b, c), logs({**a, "http.resp.status": 200})],
    ):
        raw = record([table], pages)
        assert locust_review.inspect(raw, review(raw))["tests"] == []


@pytest.mark.parametrize("avg", [1, 26, 39])
def test_impossible_client_totals_do_not_rule_out_a_frontend_match(avg):
    from test_locust_pages import MAIN, row

    table = marked()
    table[3] = MAIN + row("GET", "/cart", failures=1, avg=avg)
    table[-1] = MAIN + row("", "Aggregated", 140, 3, avg=(130 + avg) // 14)
    raw = record([query(table)], [logs(*(failed(i, key=f"k{i}", user=f"u{i}", ms=12) for i in range(3)))])
    note = locust_review.inspect(raw, review(raw))
    assert note["tables"] and note["tests"] == [] and note["group"] is None
    assert "没有符合" not in locust_review.markdown(note)


def test_too_many_failures_strictly_above_the_median():
    get = dict(zip(FIELDS, [3, 1, 10, 10, 10, 10]))
    post = dict(zip(FIELDS, [3, 2, 14, 1, 30, 10]))
    result = assignments({1: 10, 2: 11, 3: 30}, get, post)
    assert result["mean_pass"] == 1 and result["median_pass"] == 0


@pytest.mark.parametrize("swap", [False, True])
def test_all_fifteen_lines_match_in_each_cumulative_snapshot(swap):
    from experiments.business.locust_replay import population, targets

    _, cart = samples(swap)
    rows = list(population(cart))
    assert len(rows) == len({(m, path) for m, path, _ in rows}) == 14
    for step, n in enumerate((2343, 2345, 2349)):
        expected = targets(step)
        all_values = []
        for (_, _, data), target in zip(rows, expected[:-1], strict=True):
            if step == 2:
                assert len(data) == target[0]
            times = [ms for ms, _ in data[: target[0]]]
            errors = sum(failed for _, failed in data[: target[0]])
            all_values.extend(times)
            if target[5] >= 100:
                assert sorted(times)[(len(times) - 1) // 2] == 220
                assert [len(times), errors, sum(times) // len(times), min(times), max(times), 220] == target
            else:
                assert _table(times, errors) == target
        assert _table(all_values, 9) == expected[-1] == [n, 9, 79, 6, 20008, 10]
