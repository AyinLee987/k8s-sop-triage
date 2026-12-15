"""Replay the synthetic bank through an independent in-test display adapter. No Holmes install."""

import json
import re
from contextlib import contextmanager
from dataclasses import fields

import pytest

from experiments.log_sample import backend, evaluate, policy, report, worlds
from scripts import log_sample_replay as cli

BAR = "=" * 80


def reply(q, limit, rows):
    data = [row for _, row in rows][-limit:]
    n, total = len(data), len(rows)
    params = backend.parameters(q, limit)
    display = (
        f"all {n} filtered logs" if n == total else f"latest {n} of {total} filtered logs ({total - n} omitted)"
    )
    lines = [
        *data,
        BAR,
        "LOG QUERY METADATA",
        BAR,
        f"- Pod: {backend.POD}",
        "- Namespace: boutique",
        f"Total logs found before filtering: {total}",
        f"Display: Showing {display}",
        BAR,
    ]
    return backend.Response(q, params, "success" if n else "no_data", "\n".join(lines))


@contextmanager
def display_stub(_, stream, now_s, limit):
    def fetch(q):
        assert q.right <= now_s and q.left <= q.right
        inc, exc = policy.patterns(q.scope)
        candidates = []
        for ms, row in stream:
            text = json.dumps(row)
            if (
                q.left * 1000 <= ms <= q.right * 1000
                and re.search(inc, text)
                and (not exc or not re.search(exc, text))
            ):
                candidates.append((ms, text))
        return reply(q, limit, candidates)

    yield fetch


@pytest.fixture(scope="module")
def replay():
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(backend, "source", display_stub)
        return evaluate.run(None, worlds.fixtures())


def test_paired_evidence_and_no_query_above_budget(replay):
    assert replay["cases"] == 20 and len(replay["opposite_pairs"]) == 10
    assert replay["labels"] == {"yes": 10, "no": 10}
    assert replay["initially_decisive"] == 0
    assert replay["summary"]["moving"]["unresolved"] == 14
    assert replay["summary"]["wider"]["no_new_lines"] == 18
    assert replay["summary"]["slow"]["unresolved"] == 3
    adaptive = replay["summary"]["adaptive"]
    assert adaptive["complete_pairs"] == 9 and adaptive["new"] == 13
    assert adaptive["unresolved"] == 1 and adaptive["naive_wrong"] == 4 and adaptive["calls"] == 48
    for r in replay["records"].values():
        paths = r["paths"]
        assert sorted(paths) == sorted(policy.POLICIES)
        for path in paths.values():
            assert path[0] == paths["moving"][0] and len(path) <= 4
            for step in path:
                assert step["low"] <= r["slow_orders"] <= step["high"]
                assert step["decision"] in ("unknown", r["truth"])
                assert step["matched"] <= min(r["requests"], step["seen"])
        if len(paths["split"]) == 4:
            assert paths["split"][-1]["new_lines"] == 0


def test_one_counterexample_suffices_but_an_empty_page_does_not(replay):
    rows = replay["records"]
    positive, negative = rows["W12"], rows["W13"]
    path = positive["paths"]["adaptive"]
    assert path[2]["page"]["shown"] == 0 and path[2]["decision"] == "unknown"
    assert path[3]["decision"] == "yes" and path[3]["without_ranks"] == "unknown"
    assert path[3]["matched_slow"] < positive["slow"]
    assert positive["adaptive_evidence"] == {
        "first_decisive": 4,
        "minimal_supports": [[4]],
        "necessary": [4],
        "changed_after_removal": [4],
    }
    assert negative["adaptive_evidence"]["necessary"] == [3]
    assert negative["paths"]["adaptive"][-1]["matched"] == 1
    assert negative["paths"]["adaptive"][-1]["decision"] == "no"
    other = rows["W19"]
    assert other["adaptive_evidence"]["minimal_supports"] == []
    assert other["paths"]["adaptive"][-1]["matched"] == 0
    assert other["paths"]["adaptive"][-1]["naive"] == "no"
    assert other["paths"]["adaptive"][-1]["decision"] == "unknown"


def test_private_membership_cannot_steer_queries(monkeypatch):
    monkeypatch.setattr(backend, "source", display_stub)
    assert {f.name for f in fields(policy.Context)} == {"seconds", "delay", "slow"}
    assert {f.name for f in fields(policy.Page)} == {"shown", "available", "slow_orders", "slow_other"}
    world = worlds.fixtures()["W12"]
    base = evaluate.evaluate(None, world)
    # Different private identity keys, identical public counters, clock and log stream.
    changed = [dict(r, session="x") for r in world["poll"]]
    mutated = evaluate.evaluate(None, {**world, "poll": changed})
    for key, path in mutated["paths"].items():
        assert all(step["decision"] == "unknown" and step["matched"] == 0 for step in path)
        for field in ("query", "page", "bytes", "seen", "naive"):
            assert [s[field] for s in path] == [s[field] for s in base["paths"][key]]


def test_no_log_text_or_ids_leave_evaluation(replay):
    output = report.markdown(replay) + json.dumps(replay, ensure_ascii=False)
    one = worlds.fixtures()["W01"]["poll"][0]
    for value in (
        "timestamp",
        one["session"],
        one["http.req.id"],
        backend.POD,
        "request complete",
        policy.SLOW,
    ):
        assert value not in output
    assert "9 | 28 | 8" in output and "仍有 1 个未知" in output


def test_missing_or_invalid_footer_rejected():
    q = policy.Query("all", 0, 1)
    for text in ("", BAR, reply(q, 2, []).text.replace("all 0", "all 1")):
        with pytest.raises(ValueError):
            backend.visible(backend.Response(q, {"limit": 2}, "no_data", text))


def test_missing_source_and_output_collision_do_not_overwrite(tmp_path, monkeypatch):
    out = tmp_path / "report"
    args = ["--source", str(tmp_path), "--out", str(out)]
    with pytest.raises(SystemExit):
        cli.main(args)
    assert not out.exists()
    monkeypatch.setattr(backend, "source", display_stub)
    monkeypatch.setattr(cli.pinned, "_load", lambda _: None)
    bank = {"A": next(iter(worlds.fixtures().values()))}
    monkeypatch.setattr(cli.worlds, "fixtures", lambda: bank)
    assert cli.main(args) == 0
    old = (out / "results.json").read_bytes()
    assert json.loads(old)["cases"] == 1 and (out / "report.md").exists()
    with pytest.raises(SystemExit):
        cli.main(args)
    assert (out / "results.json").read_bytes() == old
