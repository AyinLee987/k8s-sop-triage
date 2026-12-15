"""Measure prompt information using canned monitors and a separately implemented tool double."""

import json
from itertools import combinations

import pytest
from test_log_count_repro import _api

from scripts import route_prompt_repro as repro


def test_four_page_ambiguity_and_exact_count_withheld(monkeypatch, tmp_path):
    calls = []
    monkeypatch.setattr(repro.window, "_load", lambda _: _api(calls))
    data = repro.reproduce(tmp_path)
    assert len(calls) == 4 * 2 * (36 + 1)
    assert data["counter"] == "utf8_only" and data["added_prompt_tokens"] is None
    assert data["monitor_requests"] == 5 and data["monitor_polls_per_run"] == 2 and data["extra_polls"] == 0
    assert data["pairs"] == data["same_original_prompt"] == 36
    assert data["same_original_and_four_replies"] == 6 and data["same_extended"] == 0
    assert [r["delays"] for r in data["trials"] if r["same_four_replies"]] == [
        list(pair) for pair in combinations((1, 2, 99, 1000), 2)
    ]
    assert not any(row["same_extended"] or row["same_cart_counts"] for row in data["trials"])
    assert all(data["within_range_control"].values())
    assert data["overlap"] == {"same_baseline_and_marginals": True, "slow_5xx_on_post": [1, 0]}
    assert data["dense_example"]["requests"] == 7000
    text = json.dumps(data)
    for token in ("synthetic-extra", "http.req", "POST /cart", "2025-", "template", "request complete"):
        assert token not in text


def test_full_prompt_context_cost_and_immutable_destination(monkeypatch, tmp_path):
    texts = []
    monkeypatch.setattr(repro.window, "_load", lambda _: _api([]))

    def encode(text):
        texts.append(text)
        return 1 + len(text.encode())

    monkeypatch.setattr(repro.log_table_eval, "local_tokenizer", lambda _: encode)
    dest = tmp_path / "answer.json"
    args = ["--source", str(tmp_path), "--out", str(dest), "--tokenizer", str(tmp_path / "dummy")]
    repro.main(args)
    assert texts and all("购物车操作" in x for x in texts)
    output = dest.read_bytes()
    data = json.loads(output)
    assert data["added_utf8_bytes"] == data["added_prompt_tokens"]
    assert data["unavailable_added_tokens"] < data["added_prompt_tokens"][0]
    assert data["counter"] == "local_reference"
    with pytest.raises(SystemExit):
        repro.main(args)
    assert dest.read_bytes() == output


@pytest.mark.parametrize("position", [0, 1, 2])
def test_summary_capture_cannot_change_acquisition(monkeypatch, position):
    original = repro._monitor

    def alter(rows, counts):
        output = list(original(rows, counts))
        if counts:
            output[position] = None
        return output

    monkeypatch.setattr(repro, "_monitor", alter)
    with pytest.raises(ValueError, match="acquisition"):
        repro._case(_api([]), repro._inputs(1, 2), None)


def test_reject_different_monitor_or_no_duration_change():
    base = {"original": "obs1", "timings": [1, 2]}
    for other in (base, {"original": "obs2", "timings": [1, 3]}):
        with pytest.raises(ValueError, match="base prompts"):
            repro._check(base, other)
