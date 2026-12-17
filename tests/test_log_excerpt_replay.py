import json
from dataclasses import replace

import pytest

from scripts import log_excerpt_replay as replay


def test_only_count_new_markers_once_even_when_repeated_across_sources():
    pages = ["payment went through\ncollector busy\nshown", "collector busy\npayment went through", "shown"]
    counts, methods = replay.compare(pages, 1)
    assert counts["options"] == 2
    assert counts["hidden"] == counts["in_pool"] == 1
    for stats in methods.values():
        assert stats["types"] == stats["hits"] == stats["complete"] == 1
        assert stats["citation_bytes"] == 8 * stats["lines"]
        assert stats["gains"] == stats["losses"] == 0


def test_coordinates_not_unique_requests_and_no_claim_from_unsupported_status():
    row = '{"message":"request complete","http.resp.status":503,"http.resp.took_ms":180}'
    pages = [row + "\ntail"] * 2 + [row.replace("503", '"503"').replace("180", "true") + "\ntail"]
    counts, methods = replay.compare(pages, 1)
    assert counts["failed"] == counts["slow"] == 2
    assert methods["round_robin"]["failed"] == methods["round_robin"]["slow"] == 2
    assert methods["novel"]["failed"] == methods["novel"]["slow"] == 1
    assert all(s["complete"] == 0 for s in methods.values())


def test_available_in_the_pool_does_not_guarantee_affordable_citation():
    text = "测试 deadline exceeded"
    pages = [text + "\nok"]
    cost = len(("[p1 l1] " + text).encode("utf8"))
    counts, methods = replay.compare(pages, 1, cap=cost - 1)
    assert counts["hidden"] == counts["in_pool"] == 1
    assert all(s["skipped"] == 1 and not s["screens"] and not s["types"] for s in methods.values())
    _, methods = replay.compare(pages, 1, cap=cost)
    assert all(s["bytes"] == cost and s["types"] == 1 for s in methods.values())


@pytest.mark.parametrize("sources", [[], ["short"], ["short\nsecond"]])
def test_no_second_screen_without_overflow(sources):
    counts, methods = replay.compare(sources, 2)
    assert not counts["options"]
    assert all(not any(v.values()) for v in methods.values())


@pytest.mark.parametrize(
    "changes",
    [
        {"bytes": True},
        {"bytes": 0},
        {"skipped": -1},
        {"skipped": False},
        {"_content": b"x"},
        {"indexes": ((0, 1),)},
        {"indexes": ((1, 0),)},
        {"indexes": ((0, 0), (0, 0))},
        {"indexes": ((0, False),)},
        {"indexes": ((0, -1),)},
    ],
)
def test_verify_before_counting_any_signals(monkeypatch, changes):
    select = replay.log_excerpt.select

    def corrupt(*a, **kw):
        result = select(*a, **kw)
        return replace(result, **changes) if kw["mode"] == "novel" else result

    monkeypatch.setattr(replay.log_excerpt, "select", corrupt)
    monkeypatch.setattr(replay.study, "_signals", lambda *a: pytest.fail("unverified sources"))
    with pytest.raises(ValueError):
        replay.compare(["hello\nok"], 1)


def test_swap_order_persists_only_aggregates(monkeypatch, tmp_path, capsys):
    pages = ["collector busy\n" + "confidential\n" * 24, "other\n" * 17, "tiny"]
    monkeypatch.setattr(replay.source, "_pages", lambda raw, counts: [("displayed", p) for p in raw])
    data = replay._totals([pages, pages[::-1]])
    for orders in data["cohort"].values():
        assert orders["visible"] == orders["reverse"]
        assert orders["visible"]["counts"]["runs"] == 2
    monkeypatch.setattr(replay, "audit", lambda: data)
    dest = tmp_path / "test.json"
    replay.main(["--out", str(dest)])
    assert json.loads(dest.read_bytes()) == data
    assert "confidential" not in dest.read_text() + capsys.readouterr().out
    with pytest.raises(SystemExit):
        replay.main(["--out", str(dest)])
    assert json.loads(dest.read_bytes()) == data
