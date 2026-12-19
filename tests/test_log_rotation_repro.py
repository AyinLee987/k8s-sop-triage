"""Offline checks for two synthetic retained inputs and a shared-input control."""

import json
import re
from datetime import UTC
from pathlib import Path
from types import SimpleNamespace

import pytest

from scripts import log_rotation_repro as replay


@pytest.fixture(scope="module")
def snapshots():
    return replay._snapshots()


def test_roll_only_loses_a_prefix_and_appends_outside_the_window(snapshots):
    stable, early, late = snapshots
    before, after = early.wire.splitlines(), late.wire.splitlines()
    assert before[307:] == after[:-307]
    assert len(set(before + after)) == 8712 + 307
    for snapshot in snapshots:
        lines = snapshot.wire.splitlines()
        assert len(lines) == 8712
        times = [line.split(" ", 2)[1] for line in lines]
        assert times == sorted(set(times))
        assert replay.pinned._at(0) < times[0] < replay.pinned._at(720_000)
        assert replay.pinned._at(720_000) < times[-1] < replay.pinned._at(788_950)
        assert len({json.loads(r.text)["http.req.id"] for r in snapshot.requests}) == len(snapshot.requests)
        assert all(json.loads(r.text)["severity"] == "debug" for r in snapshot.requests)
    assert [line.split(" ", 2)[1] for line in stable.wire.splitlines()] == [
        line.split(" ", 2)[1] for line in before
    ]
    for line in after[-307:]:
        _, stamp, text = line.split(" ", 2)
        assert replay.pinned._at(788_000) < stamp < replay.pinned._at(788_950)
        assert "http" not in text
    dropped = [json.loads(line.split(" ", 2)[2]) for line in before[:307]]
    assert [row["http.req.method"] for row in dropped] == ["GET"] * 85 + ["POST"] * 222
    assert all(100 <= row["http.resp.took_ms"] < 1000 for row in dropped[:85])
    assert all(row["http.resp.took_ms"] < 100 for row in dropped[85:])
    witness = before[306].split(" ", 2)[2]
    assert re.search(replay.counts.QUERIES["path"], witness)
    assert witness in stable.wire and witness not in late.wire


class _Params(SimpleNamespace):
    def model_dump(self):
        return vars(self).copy()


def _api(calls, mutate=None):
    """A test double that sees only prefixed lines and the tool arguments."""

    def fetch(tool, params):
        assert not tool._fetch_kubectl_logs(params, previous=True)
        wire = tool._fetch_kubectl_logs(params, previous=False)
        calls.append((params.model_dump(), wire))
        raw = wire.splitlines()
        pattern = re.compile(params.filter, re.IGNORECASE)
        matches = []
        for line in raw:
            _, stamp, text = line.split(" ", 2)
            if pattern.search(text):
                matches.append((stamp, text))
        window = [text for stamp, text in matches if params.start_time <= stamp <= params.end_time]
        page = window[-params.limit :]
        display = (
            f"latest {len(page):,} of {len(window):,} filtered logs ({len(window) - len(page):,} omitted)"
            if len(page) < len(window)
            else f"all {len(page):,} " + ("logs" if len(page) == len(raw) else "filtered logs")
        )
        bar = "=" * 80
        now = api.add_metadata.__globals__["datetime"].now(UTC)
        assert now.timestamp() == replay.pinned.BASE.timestamp() + 788.95
        data = "\n".join(
            [
                *page,
                bar,
                "LOG QUERY METADATA",
                bar,
                f"Total logs found before filtering: {len(raw):,}",
                f"Matched: {len(matches):,} logs",
                f"Display: Showing {display}",
                bar,
            ]
        )
        result = SimpleNamespace(
            data=data,
            params=params.model_dump(),
            return_code=None,
            status="success" if window else "no_data",
        )
        if mutate:
            mutate(result, len(calls))
        return result

    api = SimpleNamespace(
        add_metadata=lambda: None,
        FetchPodLogsParams=_Params,
        fetch_pod_logs=fetch,
        _parse_kubectl_logs=lambda _self, text: text,
    )
    return api


def test_four_identical_replies_and_distinct_same_input_counts(monkeypatch, snapshots):
    calls = []
    monkeypatch.setattr(replay, "_snapshots", lambda: snapshots)
    monkeypatch.setattr(replay.pinned, "_load", lambda _: _api(calls))
    result = replay.reproduce(Path("synthetic-source"))
    stable, early, late = snapshots
    assert [wire for _, wire in calls] == [stable.wire] * 5 + [early.wire] * 2 + [late.wire] * 3
    post = "method.:.POST.,.http.req.path.:./cart.,.http.resp.bytes"
    path = "path.:./cart.,.http.resp.bytes"
    suffix = ".*took_ms.:[0-9]{3},"
    assert [args["filter"] for args, _ in calls] == [post, path + suffix, path, post + suffix, post] * 2
    assert all(args["limit"] == 1 for args, _ in calls)
    assert result["same_four_replies"] and result["path_minus_post"] == 419
    assert result["queries"] == {
        "post": {"matched": 273, "in_window": 222, "shown": 1},
        "path": {"matched": 775, "in_window": 641, "shown": 1},
        "path_three": {"matched": 101, "in_window": 85, "shown": 1},
        "post_three": {"matched": 0, "in_window": 0, "shown": 0},
    }
    for world, post_count, get_count in (("stable", 222, 419), ("rotated", 0, 641)):
        assert result[world] == {
            "post_witness_in_path_input": bool(post_count),
            "shared_post": post_count,
            "shared_path_minus_post": get_count,
            "structured_get": get_count,
        }
    text = json.dumps(result, allow_nan=False)
    for secret in ("synthetic-", "http.req", "LOG QUERY", "2025-", "session", "/cart"):
        assert secret not in text


@pytest.mark.parametrize("field", ["return_code", "footer", "count", "body"])
def test_equal_visible_counts_alone_are_insufficient(monkeypatch, snapshots, field):
    def change(reply, n):
        if n == 6:
            if field == "return_code":
                reply.return_code = 1
            elif field == "footer":
                reply.data = reply.data.replace("LOG QUERY METADATA", "LOG QUERY METADATA changed")
            elif field == "count":
                reply.data = reply.data.replace("8,712", "8,711")
            else:
                reply.data = reply.data.replace("synthetic-session-", "unrelated-")

    monkeypatch.setattr(replay, "_snapshots", lambda: snapshots)
    monkeypatch.setattr(replay.pinned, "_load", lambda _: _api([], change))
    with pytest.raises(ValueError):
        replay.reproduce(Path("synthetic-source"))


def test_cli_requires_pinned_source_and_a_new_output(monkeypatch, tmp_path, capsys):
    out = tmp_path / "rotation.json"
    args = ["--source", str(tmp_path), "--out", str(out)]
    with pytest.raises(SystemExit) as err:
        replay.main(args)
    assert err.value.code == 2 and not out.exists()
    monkeypatch.setattr(replay, "reproduce", lambda _: {"synthetic": True})
    replay.main(args)
    assert json.loads(out.read_text(encoding="utf-8")) == {"synthetic": True}
    with pytest.raises(SystemExit) as err:
        replay.main(args)
    assert err.value.code == 2 and not capsys.readouterr().out
