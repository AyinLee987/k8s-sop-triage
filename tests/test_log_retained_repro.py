"""A synthetic, identity-sensitive stand-in for the isolated Holmes filtering API."""

from copy import copy
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest
from test_log_funnel import POD, STAMP, page
from test_log_stages import page as empty_page

from scripts import log_window_repro as pinned
from scripts.log_retained_repro import capture
from triage.log_preview import split_output
from triage.log_time import timestamp_ns

NOW = pinned.BASE + timedelta(seconds=120)
OPTIONS = {
    "pod": POD,
    "start_time": pinned._at(0),
    "end_time": pinned._at(1000),
    "limit": 1,
    "expanded_limit": 2,
    "now": NOW,
}


def _wire(*rows):
    return "\n".join(f"[{POD}/server] {pinned._at(ms)} {text}" for ms, text in rows)


def _ms(stamp):
    return timestamp_ns(stamp) // 1_000_000


class _Params(SimpleNamespace):
    def model_dump(self):
        return vars(self).copy()


class _API:
    FetchPodLogsParams = _Params
    TimeFilter = SimpleNamespace

    def __init__(self, defect=None):
        self.defect = defect
        self.steps = []

    def _parse_kubectl_logs(self, _, wire):
        assert not self.steps
        self.steps.append("parse")
        rows = []
        for line in wire.splitlines():
            _, stamp, text = line.split(" ", 2)
            rows.append(
                SimpleNamespace(
                    timestamp_ms=_ms(stamp), container="server", content=text
                )
            )
        if self.defect == "alias":
            rows[1] = rows[0]
        elif self.defect == "missing":
            del rows[0].timestamp_ms
        self.rows = tuple(rows)
        return SimpleNamespace(
            logs=rows, error=None, return_code=None, has_multiple_containers=False
        )

    def filter_logs(self, rows, params):
        # Both invocations must begin in source order, despite the in-place sort below.
        assert all(a is b for a, b in zip(self.rows, rows, strict=True))
        self.steps.append("filter")
        start, end = _ms(params.start_time), _ms(params.end_time)
        window = globals()["TimeFilter"](
            start_ms=start, end_ms=end + int(self.defect == "bounds")
        )
        rows.sort(key=lambda row: row.timestamp_ms)
        kept = [r for r in rows if window.start_ms <= r.timestamp_ms <= window.end_ms]
        shown = kept[-params.limit :]
        if params.limit > 1:
            if self.defect == "copy":
                shown[0] = copy(shown[0])
            elif self.defect == "order":
                shown.reverse()
            elif self.defect == "mutation":
                shown[0].content = "substitute"
            elif self.defect == "excess":
                shown.append(rows[-1])
        return shown, len(kept), False, False, 0, 0

    def format_logs(self, logs, display_container_name):
        assert not display_container_name
        self.steps.append("format")
        return "wrong" if self.defect == "body" else "\n".join(r.content for r in logs)

    def add_metadata(self, params, total_count, filtered_count_before_limit, **kwargs):
        self.steps.append("footer")
        assert not kwargs["has_multiple_containers"]
        if filtered_count_before_limit:
            _, text = page(
                total=total_count,
                available=filtered_count_before_limit,
                limit=params.limit,
                include=None,
                exclude=None,
            )
            _, text = split_output(text)
            text = text.replace(
                "-60 (UTC) to now (UTC)\n  Started: 1 minute before end time",
                f"{params.start_time} (UTC) to {params.end_time} (UTC)",
            )
        else:
            _, text = empty_page(total_count, **params.model_dump())
        if self.defect != "clock":
            text = text.replace(STAMP, datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"))
        return text.splitlines()


def test_stable_sort_duplicates_and_remaining_omissions_keep_source_positions():
    api = _API()
    wire = _wire(
        (1000, "last"), (0, "same"), (1001, "outside"), (0, "same"), (-1, "outside")
    )
    result = capture(api, wire, **OPTIONS)
    assert api.steps == [
        "parse",
        "filter",
        "format",
        "footer",
        "filter",
        "format",
        "footer",
    ]
    assert result["input_count"] == 5
    assert result["eligible_rows"] == (2, 4, 1)
    assert result["initial_rows"] == (1,)
    assert result["expanded_rows"] == (4, 1)
    assert split_output(result["expanded"][2])[0] == "same\nlast"
    assert "(1 omitted)" in result["expanded"][2]
    assert result["first"][0] | {"limit": 2} == result["expanded"][0]


def test_decision_receives_only_the_first_page_and_cannot_edit_it():
    pages = []
    for hidden in ("error", "normal"):
        api = _API()

        def decide(first, api=api):
            assert api.steps == ["parse", "filter", "format", "footer"]
            args, status, text = first
            assert status == "success" and split_output(text)[0] == "tail"
            pages.append(text)
            args["pod_name"] = "another"
            return 3

        opts = OPTIONS | {
            "expanded_limit": decide,
            "expanded_now": NOW + timedelta(seconds=5),
        }
        result = capture(api, _wire((200, hidden), (700, "tail")), **opts)
        assert (
            result["first"][0]["pod_name"] == result["expanded"][0]["pod_name"] == POD
        )
        assert result["expanded_rows"] == (1, 2)
        assert split_output(result["expanded"][2])[0] == hidden + "\ntail"
        assert (
            "00:02:00Z" in result["first"][2] and "00:02:05Z" in result["expanded"][2]
        )
    assert pages[0] == pages[1]


def test_outside_window_never_returns_as_a_success():
    result = capture(_API(), _wire((-10, "before"), (1010, "after")), **OPTIONS)
    assert (
        result["initial_rows"]
        == result["expanded_rows"]
        == result["eligible_rows"]
        == ()
    )
    assert result["first"][1] == result["expanded"][1] == "no_data"


@pytest.mark.parametrize(
    "defect",
    [
        "alias",
        "missing",
        "copy",
        "order",
        "mutation",
        "excess",
        "bounds",
        "body",
        "clock",
    ],
)
def test_reject_a_bad_capture_even_if_every_line_has_the_same_text_and_clock(defect):
    with pytest.raises(ValueError):
        capture(_API(defect), _wire((250, "same"), (250, "same")), **OPTIONS)


@pytest.mark.parametrize(
    "change",
    [
        {"limit": True},
        {"limit": 0},
        {"expanded_limit": 1},
        {"expanded_limit": lambda first: True},
        {"start_time": pinned._at(1)},
        {"end_time": "-1"},
        {"now": pinned.BASE},
        {"now": NOW.replace(tzinfo=None)},
        {"expanded_now": NOW - timedelta(seconds=1)},
        {"pod": "frontend-other"},
    ],
)
def test_invalid_scope_limits_or_clock_order(change):
    with pytest.raises(ValueError):
        capture(_API(), _wire((250, "line")), **(OPTIONS | change))
