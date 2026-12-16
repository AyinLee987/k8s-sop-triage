"""Optional HTTP comparisons stay inside the private part of an investigation."""

import json
from copy import deepcopy
from uuid import UUID

import pytest
from test_currency_draft import bound
from test_currency_timing import HOME_ID, ORDER_ID, PRIVATE, example
from test_frontend_clock import check, lines

from scripts import trajectory_review as cli
from triage import frontend_clock as clock


def test_private_and_read_only(tmp_path, monkeypatch):
    raw = bound()
    before = deepcopy(raw)
    source = tmp_path / "trace.json"
    cli.write(source, raw)
    ticket = UUID(int=1234)
    monkeypatch.setattr(cli.uuid, "uuid4", lambda: ticket)
    a, b = tmp_path / "base", tmp_path / "with"
    first = cli.prepare(source, a, review_queue=True)
    second = cli.prepare(source, b, review_queue=True, frontend_clock=True)
    assert second == {**first, "frontend_clock_notes": 1}
    for p in a.rglob("*"):
        if p.is_file() and p.name not in ("review.md", "summary.json"):
            assert p.read_bytes() == (b / p.relative_to(a)).read_bytes()
    assert not list(a.rglob("frontend_clock.*"))
    folder = b / "local" / ticket.hex
    data = cli.read_response(folder / "frontend_clock.json")
    assert data["pairs"] == [
        {
            "call": 1,
            "visible_from": 2,
            "omitted": 0,
            "order": [1, 4],
            "home": [5, 7],
            "relation": "order_first",
            "distance_ns": 782000000,
            "currency_example": True,
        }
    ]
    table = clock.markdown(data)
    assert table in (folder / "review.md").read_text(encoding="utf8")
    index = (b / "local/frontend_clock.md").read_text(encoding="utf8")
    assert f"({ticket.hex}/review.md)" in index and "### 同一前端" in index
    assert "782.000" in index and "引文对照" in index
    for secret in (HOME_ID, ORDER_ID, PRIVATE, "private", "2027-02-03"):
        assert secret not in table + json.dumps(data)
    unmarked = clock.note(raw, None)
    assert not unmarked["pairs"][0]["currency_example"]
    assert "引文对照" not in clock.markdown(unmarked)
    assert raw == before


def test_unavailable_and_invalid_signals_do_not_block_eligible_siblings(tmp_path):
    items = [bound(), bound() | {"num_compactions": 1}, example(), bound()]
    items[-1]["messages"][1]["tool_calls"] = [{}]
    for i, raw in enumerate(items, 1):
        cli.write(tmp_path / f"FL0{i}-r1.json", raw)
    out = tmp_path / "results"
    cli.main([str(tmp_path), "--out", str(out), "--frontend-clock"])
    report = cli.read_response(out / "local/summary.json")
    assert report["runs"] == 4 and report["frontend_clock_notes"] == 1
    assert len(list(out.glob("packets/*.json"))) == 4
    index = (out / "local/frontend_clock.md").read_text(encoding="utf8")
    assert "FL01-r1" in index and index.count("/review.md)") == 1


@pytest.mark.parametrize("payload", [[{}], False, {"id": "bad"}, "x", None])
def test_request_must_not_be_recovered_from_tool_reply(payload):
    raw = bound()
    request = raw["messages"][0]["tool_calls"][0]
    clean = deepcopy(request)
    request["tool_name"] = "unrelated"
    assert not clock.inspect(raw)["verified"]
    raw["messages"][1]["tool_calls"] = [clean] if payload is None else payload
    with pytest.raises(ValueError):
        clock.inspect(raw)
    assert clock.note(raw, None) is None


@pytest.mark.parametrize(
    "key,value,bad",
    [
        ("pid", 42, 43),
        ("process.pid", 1, True),
        ("pod_uid", "abc", "def"),
        ("container_id", "ctr", " ctr"),
        ("service.instance.id", "svc", {}),
        ("k8s.container.restart_count", 0, -1),
    ],
)
def test_page_must_not_mix_or_partially_identify_explicit_instances(key, value, bad):
    rows = lines()
    rows[0][key] = value
    assert check(rows) is None
    for row in rows:
        row[key] = value
    assert len(check(rows)["pairs"]) == 1
    rows[-1][key] = bad
    assert check(rows) is None


def test_small_positive_gap_is_not_printed_as_zero():
    data = clock.note(bound(), None)
    data["pairs"][0]["distance_ns"] = 1
    assert "| 0.000001 |" in clock.markdown(data)


def test_option_is_only_for_preparation(tmp_path):
    out = tmp_path / "out"
    with pytest.raises(SystemExit) as info:
        cli.main(["trace.json", "--batch", "a", "--replies", "b", "--out", str(out), "--frontend-clock"])
    assert info.value.code == 2 and not out.exists()
    with pytest.raises(TypeError):
        cli.prepare(tmp_path, out, frontend_clock=1)
    assert not out.exists()
