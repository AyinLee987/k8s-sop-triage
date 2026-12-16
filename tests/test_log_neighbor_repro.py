"""Exercise the capture logic without the optional upstream dependencies."""

import json
from datetime import datetime
from types import SimpleNamespace

import pytest

from scripts import log_neighbor_repro as repro


def _ms(stamp):
    return int(datetime.fromisoformat(stamp).timestamp() * 1000)


class _API:
    """Small stand-in with an isolated namespace for the two observer hooks."""

    TimeFilter = FetchPodLogsParams = SimpleNamespace
    fixed = False
    change_footer = False

    def __init__(self):
        self.__globals__ = {}
        self.fetch_pod_logs = self

    @staticmethod
    def _parse_kubectl_logs(_, text):
        logs = []
        for line in text.splitlines():
            prefix, body = line.split(" ", 1)
            assert prefix == "[frontend-synthetic/server]"
            stamp = None
            if body.startswith("20"):
                raw, body = body.split(" ", 1)
                stamp = _ms(raw)
            assert body == "synthetic event"
            logs.append(SimpleNamespace(timestamp_ms=stamp, content=body))
        return SimpleNamespace(logs=logs)

    def filter_logs(self, rows, params):
        start, end = _ms(params.start_time), _ms(params.end_time)
        if not self.fixed:
            start, end = start // 1000 * 1000, end // 1000 * 1000
        window = self.__globals__["TimeFilter"](start_ms=start, end_ms=end)
        rows.sort(key=lambda row: row.timestamp_ms or 0)
        kept = [r for r in rows if not r.timestamp_ms or window.start_ms <= r.timestamp_ms <= window.end_ms]
        return kept[-(params.limit or len(kept)) :], len(kept), False, False, 0, 0

    def __call__(self, tool, params):
        old = tool._fetch_kubectl_logs(params, previous=True)
        now = tool._fetch_kubectl_logs(params, previous=False)
        rows, n, *_ = self.__globals__["filter_logs"](old.logs + now.logs, params)
        footer = f"private-footer {n}"
        if self.change_footer and old.logs and old.logs[0].timestamp_ms == repro.BASE_MS - 50:
            footer += " "
        return SimpleNamespace(
            data="\n".join([*(row.content for row in rows), footer]),
            status="success" if rows else "no_data",
            params=vars(params),
        )


@pytest.fixture
def api(monkeypatch):
    local = _API()
    monkeypatch.setattr(repro.pinned, "_load", lambda _: local)
    monkeypatch.setattr(repro.pinned, "install", lambda _: setattr(local, "fixed", True))
    monkeypatch.setattr(repro.pinned, "check_loaded", lambda _: None)
    return local


def test_merged_order_missing_clock_endpoints_and_display_limit(api):
    previous, current = (900, 1001, None), (0, -1, 1000, 900)
    row = repro.trial(api, previous, current, limit=2)
    assert [item.timestamp_ms for item in row["input"]] == [
        None if ms is None else repro.BASE_MS + ms for ms in previous + current
    ]
    assert row["kept"] == [900, 1000] and row["eligible"] == 5
    assert row["applied"] == [0, 1000] and row["status"] == "success"
    assert row["page"].count("synthetic event") == 2
    assert row["params"]["limit"] == 2 and len(row["params"]) == 7
    assert repro.trial(api, previous, current, limit=None)["kept"] == [None, 0, 900, 900, 1000]
    assert repro.trial(api, (), (None,))["kept"] == [None]
    assert repro.trial(api, (), ())["status"] == "no_data"
    assert api.__globals__ == {}


def test_captures_actual_bounds_and_not_the_request(api):
    result = repro.trial(api, (), (0, 620), start=500, end=830)
    assert result["kept"] == [0] and result["applied"] == [0, 0]
    api.fixed = True
    corrected = repro.trial(api, (), (0, 620), start=500, end=830)
    assert corrected["params"] == result["params"]
    assert corrected["kept"] == [620] and corrected["applied"] == [500, 830]
    assert corrected["page"] == result["page"]


@pytest.mark.parametrize("points,limit", [((True,), 1), ((1.5,), 1), ((), 0), ((None,), False)])
def test_invalid_synthetic_input(api, points, limit):
    with pytest.raises(ValueError):
        repro.trial(api, points, (), limit=limit)


def test_pairs_and_precision_comparison_are_anonymous(api, tmp_path, capsys):
    out = tmp_path / "summary.json"
    args = ["--source", str(tmp_path), "--out", str(out)]
    assert repro.main(args) == 0
    text = out.read_text(encoding="utf8")
    result = json.loads(text)
    first, second = result["pairs"]["direction"], result["pairs"]["coarse"]
    assert first["initial"]["same_page"]
    assert first["earlier_1s"]["eligible"] == [1, 0]
    assert first["later_1s"]["eligible"] == [0, 1]
    assert all(row["same_page"] for row in second.values())
    assert second["earlier_1s"]["nearest_shown"] == [True, False]
    assert second["later_1s"]["nearest_shown"] == [False, True]
    for group in (first, second):
        assert group["both"]["eligible"] == [2, 2] and group["both"]["shown"] == [1, 1]
        assert group["both"]["nearest_shown"] == [False, True]
    assert result["fractional"]["default"]["applied_ms"] == [0, 0]
    assert result["fractional"][repro.MODE]["eligible"] == [1, 0]
    output = text + capsys.readouterr().out
    for token in ("private-footer", "synthetic event", "frontend-synthetic", "timestamp_ms", "start_time"):
        assert token not in output
    with pytest.raises(SystemExit) as error:
        repro.main(args)
    assert error.value.code == 2 and out.read_text(encoding="utf8") == text


def test_footer_only_difference_rejects_identical_page_claim(api, tmp_path, capsys):
    api.change_footer = True
    out = tmp_path / "unused.json"
    with pytest.raises(SystemExit) as error:
        repro.main(["--source", str(tmp_path), "--out", str(out)])
    assert error.value.code == 2 and not out.exists()
    assert "private-footer" not in capsys.readouterr().err and api.__globals__ == {}
