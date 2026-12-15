"""Synthetic contracts for the harness. The CLI separately runs the verified upstream code."""

import json
import re
from types import SimpleNamespace

import pytest

from scripts import log_count_repro as replay


def test_only_one_earlier_post_duration_changes():
    baseline = replay._rows(1)
    assert [row.at for row in baseline] == [-50, 250, 450, 750, 900]
    assert replay.DELAYS == (1, 2, 99, 100, 101, 999, 1000)
    for ms in replay.DELAYS:
        rows = replay._rows(ms)
        assert [row for i, row in enumerate(rows) if i != 1] == [baseline[0], *baseline[2:]]
        assert json.loads(rows[1].text) == {**json.loads(baseline[1].text), "http.resp.took_ms": ms}
        assert len({json.loads(r.text)["http.req.id"] for r in rows}) == len(rows)
        assert replay._truth(rows) == {
            "post": 2,
            "get": 1,
            "post_eq_1": 1 + int(ms == 1),
            "post_gt_1": int(ms > 1),
            "post_ge_100": int(ms >= 100),
            "post_three_digits": int(100 <= ms < 1000),
            "post_ge_1000": int(ms >= 1000),
            "max_post_ms": ms,
        }


@pytest.mark.parametrize("bad", ["1", True, -1, 1.0, None])
def test_structured_oracle_rejects_non_integer_or_negative_duration(bad):
    with pytest.raises(ValueError):
        replay._rows(bad)


class _Params(SimpleNamespace):
    def model_dump(self):
        return vars(self).copy()


def _api(calls, mutate=None):
    """Small independent double for the query and comparison contract."""

    def fetch(tool, params):
        calls.append(params.model_dump())
        assert tool._fetch_kubectl_logs(params, previous=True) == ""
        raw = tool._fetch_kubectl_logs(params, previous=False).splitlines()
        pairs = [line.split(" ", 2)[1:] for line in raw]
        matched = [(t, text) for t, text in pairs if re.search(params.filter, text)]
        inside = [text for t, text in matched if params.start_time <= t <= params.end_time]
        visible = inside[-params.limit :]
        omitted = len(inside) - len(visible)
        display = (
            f"latest {params.limit} of {len(inside)} filtered logs ({omitted} omitted)"
            if omitted
            else f"all {len(inside)} filtered logs"
        )
        bar = "=" * 80
        data = "\n".join(
            [
                *visible,
                bar,
                "LOG QUERY METADATA",
                bar,
                f"Total logs found before filtering: {len(raw)}",
                f"Matched: {len(matched)} logs",
                f"Display: Showing {display}",
                bar,
            ]
        )
        result = SimpleNamespace(
            data=data,
            status="success" if visible else "no_data",
            params=params.model_dump(),
            return_code=None,
        )
        if mutate:
            mutate(result, len(calls))
        return result

    return SimpleNamespace(
        add_metadata=lambda: None,
        FetchPodLogsParams=_Params,
        fetch_pod_logs=fetch,
        _parse_kubectl_logs=lambda _self, text: text,
    )


def test_exact_filters_limits_counterfactuals_and_no_payload_leaks(monkeypatch, tmp_path):
    calls = []
    monkeypatch.setattr(replay.pinned, "_load", lambda _: _api(calls))
    result = replay.reproduce(tmp_path)
    assert len(calls) == 35
    post = "method.:.POST.,.http.req.path.:./cart.,.http.resp.bytes"
    path = "path.:./cart.,.http.resp.bytes"
    suffix = ".*took_ms.:[0-9]{3},"
    assert [q["filter"] for q in calls] == [post, path, post + suffix, path + suffix, post] * 7
    assert [q["limit"] for q in calls] == [1, 1, 1, 1, 2] * 7
    for i in range(0, len(calls), 5):
        assert calls[i + 4] == {**calls[i], "limit": 2}
    assert result["distinct_four"] == 4 and result["distinct_limit_two"] == 7
    assert [c["earlier_post_ms"] for c in result["cases"] if c["same_four_as_1ms"]] == [1, 2, 99, 1000]
    for case in result["cases"]:
        ms = case["earlier_post_ms"]
        q = case["queries"]
        assert (q["post"]["matched"], q["post"]["in_window"], q["post"]["shown"]) == (3, 2, 1)
        assert (q["path"]["matched"], q["path"]["in_window"], q["path"]["in_window_post"]) == (4, 3, 2)
        assert q["path"]["shown_post"] == 1
        assert q["post_three"]["matched"] == q["post_three"]["in_window"] == int(100 <= ms <= 999)
        assert q["path_three"]["in_window"] == 1 + int(100 <= ms <= 999)
        assert q["path_three"]["shown_post"] == 0
        assert q["path_three"]["same_as_1ms"] is (not 100 <= ms <= 999)
        assert case["limit_two"]["max_post_ms"] == ms
        assert case["limit_two"]["same_as_1ms"] is (ms == 1)

    def check(data):
        if isinstance(data, dict):
            for item in data.values():
                check(item)
        elif isinstance(data, list):
            for item in data:
                check(item)
        else:
            assert type(data) in (int, bool)

    check(json.loads(json.dumps(result)))
    for private in ("synthetic-session", "http.req", "LOG QUERY", "frontend-synthetic", "2025-"):
        assert private not in json.dumps(result)


@pytest.mark.parametrize("change", ["footer", "return_code", "status", "params"])
def test_comparison_checks_more_than_the_displayed_body(monkeypatch, tmp_path, change):
    def mutate(reply, call):
        if call == 6:  # First page of the 2 ms case, normally identical to the 1 ms case.
            if change == "footer":
                reply.data = reply.data.replace("LOG QUERY METADATA", "LOG QUERY METADATA altered")
            elif change == "return_code":
                reply.return_code = 1
            elif change == "status":
                reply.status = "no_data"
            else:
                reply.params["limit"] = 2

    monkeypatch.setattr(replay.pinned, "_load", lambda _: _api([], mutate))
    with pytest.raises(ValueError):
        replay.reproduce(tmp_path)


def test_cli_requires_verified_source_and_never_overwrites(monkeypatch, tmp_path, capsys):
    out = tmp_path / "counts.json"
    args = ["--source", str(tmp_path), "--out", str(out)]
    with pytest.raises(SystemExit) as error:
        replay.main(args)
    assert error.value.code == 2 and not out.exists()
    monkeypatch.setattr(replay.pinned, "_load", lambda _: _api([]))
    replay.main(args)
    original = out.read_bytes()
    assert json.loads(original)["distinct_limit_two"] == 7
    with pytest.raises(SystemExit) as error:
        replay.main(args)
    assert error.value.code == 2 and out.read_bytes() == original
    assert not capsys.readouterr().out
