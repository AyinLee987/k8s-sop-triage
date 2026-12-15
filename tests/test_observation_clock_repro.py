"""The real observer reads only synthetic completions as the fake clock advances."""

import json
from datetime import datetime

import pytest

from scripts import observation_clock_repro as replay
from triage import remediate


@pytest.mark.parametrize(
    "delayed,starts,second_order,seconds",
    [
        (False, [30, 46, 62, 78], 72, 45.0),
        (True, [150, 166, 182, 198, 214, 230, 246], 240, 247),
    ],
)
def test_same_query_sees_second_order_only_on_final_poll(monkeypatch, delayed, starts, second_order, seconds):
    observer = remediate.observe
    clock = remediate.time
    reads = []

    def inspect(lc, since, **kwargs):
        start = datetime.fromisoformat(since).timestamp()
        source = lc._run

        def read(args, timeout):
            assert f"--since-time={since}" in args
            reads.append(remediate.time.time() - start)
            response = source(args, timeout)
            assert remediate.time.time() - start == reads[-1] + 1
            rows = [json.loads(s) for s in response.stdout.splitlines()]
            finished = [datetime.fromisoformat(r["timestamp"]).timestamp() - start for r in rows]
            expected = [5] if len(reads) < len(starts) else [5, second_order]
            assert finished == expected
            assert [r["http.resp.took_ms"] for r in rows] == [450, 1][: len(expected)]
            assert all(r["http.req.path"] == "/cart/checkout" and r["http.req.method"] == "POST" for r in rows)
            return response

        lc._run = read
        return observer(lc, since, **kwargs)

    monkeypatch.setattr(remediate, "observe", inspect)
    stats, result = replay._measure(delayed=delayed)
    assert remediate.time is clock
    assert reads == starts
    assert result["poll_requests"] == [1] * (len(starts) - 1) + [2]
    assert result["read_seconds"] == len(starts)
    assert result["wait_seconds"] == (90 if delayed else 45)
    assert result["since_to_read_end_seconds"] == (247 if delayed else 79)
    assert type(result["seconds"]) is type(seconds) and result["seconds"] == seconds
    assert stats["checkout_p50_ms"] == 225.5
    assert result["counted"] == {"requests": 2, "slow_180ms": 1}
    assert result["trailing"] == (result["counted"] if delayed else {"requests": 1, "slow_180ms": 0})


def test_previous_wording_reuses_the_exact_observation(monkeypatch):
    seen = []
    describe = remediate.describe

    def watch(obs, checkout):
        assert checkout and remediate.consistent_observation(obs)
        seen.append(dict(obs))
        return describe(obs, checkout=checkout)

    monkeypatch.setattr(remediate, "describe", watch)
    data = replay.reproduce()
    assert len(seen) == 4 and data["synthetic"] is True
    for case, basis, label, pair in (
        ("regular", "poll_wait", "轮询累计等待 45 秒", seen[:2]),
        ("delayed", "since", "从查询起点至读取结束约 247 秒", seen[2:]),
    ):
        versions = {row["summary_revision"]: row for row in pair}
        old, current = versions["http-v3"], versions["http-v4"]
        assert current == {**old, "seconds_basis": basis, "summary_revision": "http-v4"}
        assert "seconds_basis" not in old and data[case]["seconds_basis"] == basis
        assert data[case]["new_label"] == label
        assert data[case]["old_label"] == f"最近 {old['seconds']:.0f} 秒"


@pytest.mark.parametrize("change", ["basis", "duration", "label", "count"])
def test_do_not_report_success_if_clock_or_summary_drift(monkeypatch, change):
    observer, describe = remediate.observe, remediate.describe

    def alter_observation(*args, **kwargs):
        stats = observer(*args, **kwargs)
        if change == "basis":
            stats["seconds_basis"] = "since"
        if change == "duration":
            stats["seconds"] = 79
        return stats

    def alter_wording(obs, checkout):
        text = describe(obs, checkout=checkout)
        if obs.get("seconds_basis") == "poll_wait":
            if change == "label":
                return text.replace("轮询累计等待 45 秒", "最近 45 秒")
            if change == "count":
                return text.replace("225.5", "226.5")
        return text

    monkeypatch.setattr(remediate, "observe", alter_observation)
    monkeypatch.setattr(remediate, "describe", alter_wording)
    with pytest.raises(ValueError):
        replay.reproduce()


def test_cli_only_emits_aggregate_json_and_never_overwrites(tmp_path, capsys):
    replay.main([])
    text = capsys.readouterr().out
    parsed = json.loads(text)
    assert parsed == replay.reproduce()
    for marker in (
        "http.req",
        "synthetic-order",
        "synthetic-session",
        "2026-",
        "timestamp",
        "T00:",
        "request complete",
    ):
        assert marker not in text
    out = tmp_path / "clock.json"
    args = ["--out", str(out)]
    replay.main(args)
    assert json.loads(out.read_text(encoding="utf-8")) == parsed
    out.write_text("preserve", encoding="utf-8")
    with pytest.raises(SystemExit) as error:
        replay.main(args)
    assert error.value.code == 2
    assert out.read_text(encoding="utf-8") == "preserve"
    assert not capsys.readouterr().out
