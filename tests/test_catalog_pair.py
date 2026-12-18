"""Only revealed, client-side evidence is available to the two-step check."""

import json

import pytest
from test_checkout_paid_wait import _rows

from experiments.business import catalog_pair as pair


@pytest.fixture
def frontend():
    def trial(name, reply=0, detail=0, write=0):
        total = reply + 5 * detail + write
        return {
            "case": name,
            "http_status": 200,
            "displayed": 4,
            "request_ms": total,
            "marker_to_complete_ms": total,
            "marker_to_list_reply_ms": reply,
            "list_reply_to_last_detail_ms": detail * 5,
            "last_detail_to_complete_ms": write,
            "detail_rpc_ms": [detail] * 5,
        }

    return {
        "revision": pair.upstream.REVISION,
        "clock": "testing/synctest",
        "cases": [
            trial("control"),
            trial("five_details", detail=81),
            trial("first_write", write=405),
            trial("list_reply", reply=405),
        ],
    }


def test_paired_intervals_do_not_identify_a_shared_method(frontend):
    measurements = pair.compare(frontend, _rows())
    assert measurements["pairs"] == 36 and measurements["interval_pairs"] == 2
    assert measurements["checkout_only_screen"] == 6
    assert measurements["recommendations_only_screen"] == 12
    assert measurements["double_matches"] == 2
    known = {"tp": 2, "tn": 34, "fp": 0, "fn": 0, "unknown": 0}
    assert measurements["policies"] == {
        "checkout_first": {**known, "groups": 42, "durations": 66},
        "recommendations_first": {**known, "groups": 48, "durations": 192},
        "read_both": {**known, "groups": 72, "durations": 216},
    }
    frontend["cases"].reverse()
    assert pair.compare(frontend, _rows()) == measurements


@pytest.mark.parametrize("side", ["checkout", "recommendations"])
@pytest.mark.parametrize("hit", [True, False])
def test_reader_reveals_one_group_at_a_time(side, hit):
    calls = []

    def read(name):
        calls.append(name)
        assert name == side or hit
        if name == "checkout":
            return (95 if hit else 0,)
        return (8,) * 5 if hit else (0,) * 5

    assert pair.probe(95, 40, read, policy=side + "_first") is hit
    assert calls[0] == side and len(set(calls)) == len(calls) == 1 + hit


@pytest.mark.parametrize("value", [None, 0, -5, 0.01, True])
def test_missing_totals_do_not_request_spans(value):
    def forbidden(_):
        pytest.fail("read without two intervals")

    assert pair.probe(value, 5, forbidden, policy="checkout_first") is None
    assert pair.probe(5, value, forbidden, policy="recommendations_first") is None


@pytest.mark.parametrize(
    "bad", [None, (), (1,), (True,), (3.0,), (6,), (-1,), [5], (1, 4)]
)
def test_unverified_checkout_is_not_a_negative(bad):
    assert (
        pair.probe(5, 20, {"checkout": bad}.__getitem__, policy="checkout_first")
        is None
    )


@pytest.mark.parametrize(
    "bad",
    [
        None,
        (1,) * 4,
        (1,) * 6,
        (False,) * 5,
        (1.0,) * 5,
        (1, 1, 0, 1, 1),
        (-1, 2, 1, 1, 2),
        (2,) * 5,
    ],
)
def test_second_probe_missing_partial_or_wrong_detail_count(bad):
    values = {"checkout": (9,), "recommendations": bad}
    assert pair.probe(9, 5, values.__getitem__, policy="checkout_first") is None


@pytest.mark.parametrize(
    "fault",
    ["revision", "clock", "extra", "client", "server", "order", "case", "control"],
)
def test_wrong_or_incomplete_trials_stop_before_scoring(frontend, monkeypatch, fault):
    orders = _rows()
    monkeypatch.setattr(
        pair, "probe", lambda *_a, **_kw: pytest.fail("unverified scoring")
    )
    if fault in {"revision", "clock", "extra"}:
        frontend[fault] = "other"
    elif fault in {"server", "client"}:
        orders[2][fault + "_ns"][1] = 0
    elif fault == "order":
        orders.reverse()
    elif fault == "case":
        frontend["cases"][1]["detail_rpc_ms"].pop()
    else:
        frontend["cases"][0]["detail_rpc_ms"] = [False] * 5
    with pytest.raises(ValueError):
        pair.compare(frontend, orders)


def test_in_memory_trials_share_no_service_or_server_values(
    tmp_path, frontend, monkeypatch, capsys
):
    def checkout(source, forward, name):
        assert (
            source == tmp_path and forward is False and name == "TestCheckoutPaidWait"
        )
        return _rows()

    monkeypatch.setattr(pair.recommendation_wait, "run", lambda source: frontend)
    monkeypatch.setattr(pair.checkout_context, "_run", checkout)
    pair.main(["--source", str(tmp_path)])
    result = capsys.readouterr()
    assert not result.err
    assert json.loads(result.out) == pair.compare(frontend, _rows())
    assert not any(
        v in result.out
        for v in ("client_ns", "server_ns", "five_details", "case", "src/")
    )


def test_go_failure_is_not_echoed_or_scored(tmp_path, monkeypatch, capsys):
    def fail(source):
        raise RuntimeError("untrusted result")

    monkeypatch.setattr(pair.recommendation_wait, "run", fail)
    with pytest.raises(SystemExit) as exit_info:
        pair.main(["--source", str(tmp_path)])
    result = capsys.readouterr()
    assert exit_info.value.code == 2 and not result.out
    assert "untrusted" not in result.err
