"""Synthetic formatter and character-count controls only. No Go, Holmes or tokenizer required."""

import json
from copy import deepcopy

import pytest
from test_cart_filter import lines
from test_cart_mix import _render

from experiments.business import cart_verbose as verbose
from triage.log_time import timestamp_ns


def _stub(monkeypatch):
    monkeypatch.setattr(verbose.f, "_wire", lambda rows, order: tuple(rows))
    monkeypatch.setattr(verbose.retained, "_parse", lambda api, wire, pod: wire)
    monkeypatch.setattr(verbose.retained, "_fields", lambda data: data)
    monkeypatch.setattr(verbose.f, "_render_checked", _render)


@pytest.mark.parametrize("n", [0, 1, 32, 63, 64])
@pytest.mark.parametrize("target", [7, 11, 15])
def test_only_one_request_gains_timed_debug_records_between_its_error_and_completion(n, target):
    original = verbose.cost._longer_ids(lines())
    for sequence in verbose.f._SEQUENCES.values():
        rows, order = verbose._stream(original, sequence, target, n)
        assert len(rows) == 83 and rows[:19] == original and sorted(order) == list(range(83))
        assert tuple(i for i in order if i < 19) == sequence
        assert [i for i in order if json.loads(rows[i]).get("http.resp.status") == 500] == [3, 7, 11, 15]
        error, complete = (json.loads(rows[k]) for k in (target - 1, target))
        previous = timestamp_ns(error["timestamp"])
        for i in range(19, 19 + n):
            row = json.loads(rows[i])
            assert order.index(target - 1) < order.index(i) < order.index(target)
            stamp = timestamp_ns(row["timestamp"])
            assert previous < stamp < timestamp_ns(complete["timestamp"])
            previous = stamp
            for key in ("http.req.id", "session", "http.req.method", "http.req.path"):
                assert row[key] == error[key] == complete[key]
            assert row["severity"] == "debug"
            assert row["message"] not in ("request started", "request error", "request complete")
            assert not {"http.resp.status", "http.resp.took_ms", "error"}.intersection(row)
        assert all(json.loads(raw) == {"message": "background"} for raw in rows[19 + n :])


@pytest.mark.parametrize("n", [-1, 65, True, 1.0])
def test_volume_is_a_bounded_integer(n):
    with pytest.raises(ValueError):
        verbose._stream(lines(), tuple(range(19)), 7, n)


def test_all_volumes_cite_original_targets_and_account_for_other_requests_lost(monkeypatch):
    _stub(monkeypatch)
    before = lines()
    source = deepcopy(before)
    report = verbose.experiment(None, source, len)
    assert source == before
    assert report["same_initial_response"] == len(report["trials"]) == 390
    assert report["limit"] == 60
    assert {(t["order"], t["verbose_line"], t["extra"]) for t in report["trials"]} == {
        (order, line, n) for order in ("serial", "interleaved") for line in range(1, 4) for n in range(65)
    }
    for t in report["trials"]:
        n, line = t["extra"], t["verbose_line"]
        group, events = (t["strategies"][name] for name in ("group", "events_only"))
        # In serial order an extra row cannot displace a later request.
        # Interleaved, all three errors precede the first completion.
        if t["order"] == "serial":
            lost = [k for k, boundary in enumerate((51, 55, 59), 1) if k <= line and n >= boundary]
        else:
            lost = [k for k, boundary in enumerate((55, 56, 57), 1) if n >= boundary]
        assert group["unresolved"] == lost and group["hits"] == 3 - len(lost)
        assert group["rows"] == min(60, n + 12) and group["omitted"] == max(0, n - 48)
        assert events["hits"] == 3 and not events["unresolved"]
        assert events["rows"] == 9 and events["omitted"] == 0
        for observation in (group, events):
            assert observation["lookups"] == 1
            assert observation["total"] == observation["args"] + observation["reply"]
            assert observation["reply"] > observation["body_alone"]
        assert events["args"] > group["args"]
        assert events["total"] < group["total"]
    brief = report["summary"]
    assert brief["group"]["first_loss"] == {"serial": 51, "interleaved": 55}
    assert brief["group"]["other_targets_lost"] == 92
    assert brief["group"]["unresolved"] == 149
    assert brief["group"]["complete"] == 318 and brief["group"]["no_hits"] == 30
    assert brief["events_only"]["complete"] == 390 and brief["events_only"]["no_hits"] == 0
    assert brief["events_only"]["recovered"] == brief["group"]["targets"] == 1170
    for name, result in brief.items():
        totals = [t["strategies"][name]["total"] for t in report["trials"]]
        assert (result["min_tokens"], result["max_tokens"], result["total_tokens"]) == (
            min(totals),
            max(totals),
            sum(totals),
        )
    serialized = json.dumps(report)
    for private in ("viewer", "example-", "cart diagnostic", "http.req", "request complete", "server:"):
        assert private not in serialized


@pytest.mark.parametrize("damage", ["citation", "code", "missing", "substitution", "first_reply"])
def test_wrong_positions_and_an_informative_first_response_are_rejected(monkeypatch, damage):
    _stub(monkeypatch)
    monkeypatch.setattr(verbose, "_COUNTS", (0, 64))
    link = verbose.cart_focus.link_group
    calls = 0

    def changed_match(*args, **kwargs):
        item = link(*args, **kwargs)
        ref = item["recovered"][0]["later"]
        if damage == "citation":
            ref["error_line"] += 1
        elif damage == "code":
            ref["code"] = "Internal"
        elif damage == "missing":
            item["unresolved"].append(1)
        return item

    def changed_reply(*args):
        nonlocal calls
        params, data, shown = _render(*args)
        if params["limit"] == 3:
            calls += 1
            if damage == "first_reply" and calls == 2:
                data = data.replace("2026-01-01T00:00:00Z", "2026-01-01T00:00:01Z")
        elif damage == "substitution":
            data = data.replace("view user cart", "other event", 1)
        return params, data, shown

    monkeypatch.setattr(verbose.cart_focus, "link_group", changed_match)
    monkeypatch.setattr(verbose.f, "_render_checked", changed_reply)
    with pytest.raises(ValueError):
        verbose.experiment(None, lines(), len)
