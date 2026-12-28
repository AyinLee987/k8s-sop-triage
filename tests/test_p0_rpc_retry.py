"""All model calls and source answers are synthetic."""

import io

import pytest

from scripts import p0_rpc_cards
from scripts import p0_rpc_retry as retry
from scripts import p0_rpc_retry_eval as evaluator
from scripts.harness_session import put
from scripts.p0_rpc_trial import MENU, final_packet, step


def fixture():
    data = []
    paths = []
    for i in range(21):
        o = {
            "pair": [{"send": x, "done": x + 220, "elapsed": 220} for x in [1, 2]],
            "new_gap": True,
        }
        cards = {
            "direct": {"send": 102, "done": 214, "elapsed": 112},
            "callbacks": list(range(-1, 230, 10)),
            "peak": 301,
        }
        start = {"keep": "BQR", "lead": "Q"}
        second = {"keep": "BQR", "lead": "R"}
        cells = [
            step(start, "peak" if i < 6 else "callbacks", cards),
            step(second, "direct", cards),
        ]
        end = {
            "action": "stop",
            "keep": "BQ" if i < 6 else "QR" if i < 8 else "Q",
            "lead": "Q",
        }
        data.append((o, cards))
        paths.append([i, final_packet(o, MENU, cells, end)])
    return data, paths


def test_public_prefix():
    data, paths = fixture()
    _, p = paths[0]
    _, cards = data[0]
    multi, finals = retry.select(data, paths)
    assert multi == list(range(6)) and len(finals) == 15
    assert [len(b) for b in retry.schedule(multi, finals)] == [60] * 3
    for a in retry.EARLY:
        prefix, prompt, _ = retry.prepare(p, cards, a)
        assert len(prefix) == 1 and prefix[0]["lead"] == "Q"
        assert '"submitted"' not in prompt
    a = retry.prepare(p, cards, "second_old")[0]
    b = retry.prepare(p, cards, "second_swap")[0]
    assert a[0] == b[0] and a[1]["lead"] == b[1]["lead"]
    assert a[1]["read"] == "direct" and b[1]["read"] == "callbacks"
    assert a == p["history"]
    assert (
        retry.prepare(p, cards, "reminder")[1].replace(retry.REMINDER + "\n", "")
        == retry.prepare(p, cards, "ordinary")[1]
    )
    with pytest.raises(ValueError):
        retry.select(data, paths[1:])


def test_complete_trial(monkeypatch, tmp_path):
    data, paths = fixture()
    monkeypatch.setattr(retry.trial, "execute", lambda *a, **k: (data, {}, paths, []))
    monkeypatch.setattr(p0_rpc_cards, "truth", lambda: [{"mode": "Q"} for p in paths])

    def fake(folder, prompt, shape, *, fixed_read):
        assert fixed_read
        options = shape["properties"]["action"]["enum"]
        obj = {
            "usage": {"input_tokens": 123, "output_tokens": 1},
            "seconds": 4,
            "result": {
                "action": options[0],
                "lead": "Q",
                "keep": "Q",
                "reason": "test",
            },
        }
        if not folder.exists():
            folder.mkdir(parents=True)
            put(folder / "session.json", obj)
        return obj

    monkeypatch.setattr(retry, "call", fake)
    monkeypatch.setattr(retry, "verify_session", fake)
    d = tmp_path / "private"
    _, _, actions = retry.execute(tmp_path, d, audit=False)
    monkeypatch.setattr(
        retry, "call", lambda *_a, **_k: pytest.fail("unexpected paid usage")
    )
    rows = evaluator.score(tmp_path, d, audit=False)
    assert rows == evaluator.score(tmp_path, d)
    assert len(rows) == 180 and sum(r["calls"] for r in rows) == 234
    assert sum(r["tokens"] for r in rows) == 234 * 124
    for r in rows:
        if r["arm"] in retry.LATE:
            assert r["lucky"] and not r["solved"]
        if r["arm"] in retry.FINAL:
            assert r["solved"] and r["exact"]
    out = io.StringIO()
    evaluator.publish(rows, out)
    assert len(out.getvalue().splitlines()) == 181
    assert "reason" not in out.getvalue()
    with pytest.raises(ValueError):
        evaluator.locations(data, paths, actions[:-1])
    (d / "block-3.json").write_text("[]")
    with pytest.raises(ValueError):
        retry.execute(tmp_path, d)
