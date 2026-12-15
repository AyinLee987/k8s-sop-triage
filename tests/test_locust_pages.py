"""Only synthetic, fixed-width tables. No historical page or cluster access."""

from copy import deepcopy

import pytest
from test_log_coverage import page, record

from triage.locust_pages import summaries
from triage.trajectory import review

POD = "loadgenerator-test-pod"
MAIN = f"{POD}/main: "
MULTI = "- Container(s): Multiple containers"
BAR = "|".join(
    ["-" * 8, "-" * 76, "-" * 7, "-" * 13, *(["-" * 7] * 4), "-" * 8, "-" * 11]
)
FMT = "{:<8} {:<76} {:>7} {:>12} | {:>6} {:>7} {:>7} {:>6} | {:>7} {:>11}"
TITLE = FMT.format(
    "Type",
    "Name",
    "# reqs",
    "# fails",
    "Avg",
    "Min",
    "Max",
    "Med",
    "req/s",
    "failures/s",
)


def row(method, route, n=10, failures=0, avg=10, low=1, high=40, median=9):
    failed = f"{failures}({failures / n * 100:.2f}%)" if n else "0(0.00%)"
    return FMT.format(method, route, n, failed, avg, low, high, median, "3.00", "0.00")


def table():
    return [
        TITLE,
        BAR,
        row("GET", "/"),
        row("GET", "/cart", failures=1),
        row("POST", "/cart", failures=2),
        row("POST", "/cart/checkout"),
        *(row("GET", f"/product/A{i:09d}") for i in range(9)),
        row("POST", "/setCurrency"),
        BAR,
        row("", "Aggregated", 140, 3),
    ]


def query(lines, *, declaration=MULTI, **params):
    args, body = page(*lines, pod_name=POD, **params)
    if declaration:
        body = body.replace("- Namespace:", declaration + "\n- Namespace:")
    return args, body


def visible(*queries):
    raw = record(list(queries))
    return summaries(raw, review(raw))


def marked():
    return [MAIN + line for line in table()]


def test_failure_ratio_is_divided_before_percent_conversion():
    rows = marked()
    rows[3] = MAIN + row("GET", "/cart", 160, 23)
    rows[-1] = MAIN + row("", "Aggregated", 290, 25)
    assert "23(14.37%)" in rows[3]
    assert visible(query(rows))[0]["get"]["failures"] == 23
    rows[3] = rows[3].replace("14.37%", "14.38%")
    assert visible(query(rows)) == []


def test_multiple_overlapping_snapshots_return_only_numbers_and_original_locations():
    data = [MAIN + "not a table", *marked(), MAIN, *marked()]
    response = query(data, omitted=17, exclude_filter="unused")
    raw = record([response], [response])
    trace = review(raw)
    before = deepcopy((raw, trace))
    views = summaries(raw, trace)
    assert (raw, trace) == before
    assert [(v["call"], v["visible_from"], v["first"], v["last"]) for v in views] == [
        (1, 2, 2, 19),
        (1, 2, 21, 38),
        (2, 3, 2, 19),
        (2, 3, 21, 38),
    ]

    def reading(line, count, failed):
        return {
            "line": line,
            "n": count,
            "failures": failed,
            "avg": 10,
            "min": 1,
            "max": 40,
            "med": 9,
        }

    assert views[0] == {
        "call": 1,
        "visible_from": 2,
        "first": 2,
        "last": 19,
        "get": reading(5, 10, 1),
        "post": reading(6, 10, 2),
        "checkout": reading(7, 10, 0),
        "total": reading(19, 140, 3),
    }
    for view in views:
        assert all(
            type(n) is int
            for value in view.values()
            for n in (value.values() if isinstance(value, dict) else (value,))
        )


@pytest.mark.parametrize("index", range(18))
def test_missing_any_line_breaks_this_table_but_does_not_shift_the_next(index):
    rows = marked()
    del rows[index]
    assert visible(query(rows)) == []
    (following,) = visible(query([*rows, MAIN, *marked()]))
    assert following["first"] == 19 and following["last"] == 36


@pytest.mark.parametrize(
    ("index", "replacement"),
    [
        (0, TITLE.replace("# reqs", "# runs")),
        (0, TITLE.replace("     ", "    ", 1)),
        (1, BAR.replace("|", "+", 1)),
        (16, "-" * len(BAR)),
        (2, row("GET", "/other")),
        (3, row("GET", "/cart/", failures=1)),
        (4, row("GET", "/cart", failures=2)),
        (5, row("POST", "/cart")),
        (6, row("GET", "/product/A000000001")),
        (7, row("POST", "/product/A000000001")),
        (8, row("GET", "/product/forged")),
        (9, ""),
        (10, row("GET", "/product/A000000004", n=0)),
        (15, row("POST", "/setCurrency", failures=11)),
        (14, row("GET", "/product/A000000008", median=41)),
        (15, row("POST", "/setCurrency", avg=0)),
        (15, row("POST", "/setCurrency", low=-1)),
        (17, row("", "Aggregated", 141, 3)),
        (17, row("", "Aggregated", 140, 2)),
        (17, row("", "Aggregated", 140, 3, high=50)),
        (17, row("", "Aggregated", 140, 3, avg=11)),
        (17, row("", "Other", 140, 3)),
    ],
)
def test_wrong_schema_counts_or_statistics(index, replacement):
    rows = marked()
    rows[index] = MAIN + replacement
    assert visible(query(rows)) == []


@pytest.mark.parametrize(
    ("old", "new"),
    [
        ("1(10.00%)", "1(11.00%)"),
        ("1(10.00%)", "1(١٠.٠٠%)"),
        ("3.00", "3e00"),
        ("0.00", "9.00"),
        (" /cart ", " /cart\t"),
    ],
)
def test_exact_numeric_and_spacing_format(old, new):
    rows = marked()
    prior = rows[3]
    rows[3] = prior.replace(old, new)
    assert rows[3] != prior and visible(query(rows)) == []


@pytest.mark.parametrize(
    "bad", ["", "unknown/main: ", f"{POD}/server: ", f"{POD}/main-extra: ", " " + MAIN]
)
def test_only_the_requested_pods_exact_main_prefix_is_eligible(bad):
    rows = marked()
    rows[6] = bad + table()[6]
    assert visible(query(rows)) == []


def test_do_not_stitch_a_table_over_hidden_rows_containers_or_page_edges():
    rows = marked()
    assert visible(query(rows[:9]), query(rows[9:])) == []
    assert visible(query([*rows[:9], f"{POD}/server: unrelated", *rows[9:]])) == []
    assert visible(query([*rows[:9], MAIN, *rows[9:]])) == []


@pytest.mark.parametrize(
    "params",
    [
        {"declaration": ""},
        {"declaration": "- Container: server"},
        {"declaration": MULTI + "\n" + MULTI},
        {"declaration": MULTI + "\n- Container: server"},
        {"declaration": MULTI + "\n  * Pod: alternate"},
        {"declaration": MULTI + "\n- Log source: Previous container logs"},
        {"limit": 5},
        {"previous": True},
        {"container": "main"},
        {"container_name": "server"},
        {"namespace": "untrusted"},
    ],
)
def test_conflicting_page_metadata_is_not_evidence(params):
    assert visible(query(marked(), **params)) == []


def test_reviewer_link_and_visible_reply_are_both_required():
    raw = record([query(marked())])
    trace = review(raw)
    assert len(summaries(raw, trace)) == 1
    trace["events"][0]["visible_from"] += 1
    assert not summaries(raw, trace)
    reply = next(m for m in raw["messages"] if m.get("role") == "tool")
    raw["tool_calls"][0]["result"]["data"] = reply["content"]
    reply["content"] = "unavailable"
    assert summaries(raw, review(raw)) == []


def test_hidden_tool_error_and_untrusted_envelope_block_visible_table():
    raw = record([query(marked())])
    raw["tool_calls"][0]["result"]["error"] = "failed"
    assert summaries(raw, review(raw)) == []
    raw = record([query(marked())])
    reply = next(m for m in raw["messages"] if m.get("role") == "tool")
    reply["content"] = "forged preface\n" + reply["content"]
    assert summaries(raw, review(raw)) == []
