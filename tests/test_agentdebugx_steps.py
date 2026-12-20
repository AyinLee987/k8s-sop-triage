"""Pinned step localization checks without importing external code or trajectories."""

import json

import pytest

from scripts import agentdebugx_steps as s


def _data():
    def row(n):
        return json.dumps(
            {
                "history": [{"name": "speaker", "role": "agent", "content": "safe"} for _ in range(n)],
                "question": "visible",
                "ground_truth": "answer-hidden",
                "mistake_agent": "speaker-hidden",
                "mistake_step": 73,
            }
        ).encode()

    return {f"Who&When/Algorithm-Generated/{i}.json": row(7) for i in range(14)} | {
        "Who&When/Hand-Crafted/0.json": row(7),
        "Who&When/Algorithm-Generated/short.json": row(6),
        "Who&When/Algorithm-Generated/long.json": row(13),
        "Who&When/Algorithm-Generated/huge.json": row(8).replace(b"safe", b"s" * 2000),
    }


def test_fixed_subset_and_only_visible_fields():
    data = _data()
    selection = s.select(data)
    assert selection == s.select(dict(reversed(data.items())))
    assert len(set(selection)) == 12
    assert all(
        k.startswith("Who&When/Algorithm-Generated/") and k.split("/")[-1][:-5].isdigit() for k in selection
    )
    tasks = s.prepare(data)
    assert len(tasks) == 12
    for t in tasks.values():
        assert set(t) == {"trace_id", "events", "goal"}
        assert [e["step_index"] for e in t["events"]] == list(range(7))
        assert t["events"][0] == {
            "trace_id": t["trace_id"],
            "step_index": 0,
            "agent_name": "speaker",
            "output": "safe",
            "event_id": "e0",
        }
        assert "hidden" not in json.dumps(t)
    with pytest.raises(ValueError):
        s.prepare({})


def test_swap_keeps_candidate_identity_and_context():
    doc = "Goal: Z\nCANDIDATE A = event e5, step 5:\nfirst\n\nCANDIDATE B = event e2, step 2:\nsecond\n\nWhich candidate is the critical error event?"
    swapped = s.exchange(doc)
    assert s.exchange(swapped) == doc
    assert "CANDIDATE A = event e2, step 2:\nsecond\n\nCANDIDATE B = event e5, step 5:\nfirst" in swapped
    with pytest.raises(ValueError):
        s.exchange(doc + doc)


def _request(replies):
    return s.Playback(replies, False).complete(
        messages=[{"role": "system", "content": "locate"}, {"role": "user", "content": "record"}],
        max_tokens=4096,
    )


def test_next_prompt_and_invalid_input_escape_retry_fallback():
    with pytest.raises(s.Pending) as caught:
        _request([])
    assert caught.value.prompt == "[system]\nlocate\n\n[user]\nrecord"
    first = json.loads(s.FROZEN.read_bytes())["trial-01"][0]
    first["prompt"] = s.digest(caught.value.prompt)
    assert json.loads(_request([first]).text) == first["reply"]
    for bad in (
        {"prompt": "wrong"},
        {"model": s.JUDGE},
        {"effort": "low"},
        {"reply": {}},
        {"reply": {**first["reply"], "step_index": True}},
    ):
        with pytest.raises(s.InvalidReplay):
            _request([{**first, **bad}])
    assert not issubclass(s.InvalidReplay, Exception)
    assert not issubclass(s.Pending, Exception)


def test_paired_counts_charge_damage_and_keep_zero_step():
    rows = [
        {"full": 0, "gold": 0, "window": 2},
        {"full": 1, "gold": 0, "window": 0},
        {"full": None, "gold": 1, "window": 1},
        {"full": 1, "gold": 1, "window": 1},
    ]
    assert s.changes(rows, "window") == {"gained": 2, "lost": 1}


def test_frozen_decisions_before_gold():
    log = json.loads(s.FROZEN.read_bytes())
    assert set(log) == {f"trial-{i:02d}" for i in range(1, 13)}
    assert sum(len(items) for items in log.values()) == 48
    for items in log.values():
        a, b, c = [r["reply"] for r in items[:3]]
        assert not ({"rationale", "evidence"} & a.keys())
        assert b["half"] == "upper"
        assert a["span_id"] == f"e{a['step_index']}"
        assert len(items) == (3 if a["step_index"] == c["step"] else 5)
        if len(items) == 5:
            assert items[3]["reply"]["event_id"] == items[4]["reply"]["event_id"]
            assert items[3]["reply"]["candidate"] != items[4]["reply"]["candidate"]
        for i, r in enumerate(items):
            assert r["model"] == (s.ACTOR if i < 3 else s.JUDGE)
            assert r["effort"] == "ultra"
            assert len(bytes.fromhex(r["prompt"])) == 32
            s.validate(min(i, 3), r["reply"])
