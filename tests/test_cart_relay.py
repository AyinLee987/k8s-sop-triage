"""A real second server breaks equivalences fitted to one-hop controls."""

import json
from copy import deepcopy
from itertools import combinations, product

import pytest
from test_cart_returns import rows

from experiments.business import cart_relay, cart_return_review
from triage import quote_receiver

_U = "Unimplemented"


def panel():
    current = rows()
    handler, after, client, ok = current[3:]
    middle = {**deepcopy(client), "case": "relay", "inner_client": _U}
    return [
        {**row, "relay_tap": 1, "relay_inner": row["dispatch_return"], "relay_return": row["inner_client"]}
        for row in (handler, after, middle, client, ok)
    ]


def observation(**changes):
    row = panel()[2]
    return {
        **cart_return_review.project(row, bound=True, single=True),
        "relay_tap": 1,
        "relay_inner": "OK",
        "relay_return": _U,
        **changes,
    }


def test_endpoint_ambiguities_and_lost_return_status():
    data = panel()
    before = deepcopy(data)
    report = cart_relay.measure(data)
    assert data == before and report == cart_relay.measure(data[::-1])
    assert report["summary"] == {
        "requests": 5,
        "linked_arrivals": 10,
        "identical_failures": 4,
        "pairs": 6,
        "entry": 0,
        "method_dispatch": 5,
        "method_client": 5,
        "dispatch_client": 5,
        "three_returns": 6,
    }
    assert report["decisions"]["relay"] == {"endpoints": ["dispatch_to_client"], "with_relay": ["relay_return"]}
    assert [r["inside_relay"] for r in report["relay_masks"]] == [1, 0, 0, 0]
    assert [r["between_endpoints"] for r in report["relay_masks"]] == [0, 1, 1, 1]
    assert report["comparisons"]["method_dispatch"]["indistinguishable"] == [["client", "relay"]]
    assert report["comparisons"]["method_client"]["indistinguishable"] == [["after", "relay"]]
    assert report["comparisons"]["dispatch_client"]["indistinguishable"] == [["after", "handler"]]
    assert not any(s in json.dumps(report) for s in ("rpc error", "request_id", "hipstershop"))
    fields = ["method_return", "dispatch_return", "relay_inner", "relay_return", "inner_client"]
    for width in range(1, 4):
        complete = [
            list(subset)
            for subset in combinations(fields, width)
            if len({tuple(r[k] for k in subset) for r in data[:-1]}) == 4
        ]
        if width == 3:
            assert report["smallest_complete_sets"] == complete
        else:
            assert not complete


def test_both_links_required_and_no_misattribution_to_relay_from_endpoint_data():
    assert quote_receiver.review(observation()) is None
    assert quote_receiver.review_relay(observation(bound=False)) is None
    for key in observation():
        view = observation()
        del view[key]
        assert quote_receiver.review_relay(view) is None
    for data in (
        {"case": "relay"},
        {"relay_tap": True},
        {"tap": 0},
        {"single": False},
        {"relay_tap": 2},
        {"relay_inner": False},
        {"relay_return": ""},
        {"relay_tap": None},
        {"relay_inner": "private"},
    ):
        assert quote_receiver.review_relay(observation(**data)) is None
    linked = quote_receiver.describe(quote_receiver.review_relay(observation()))
    assert "转发服务收到 OK，其拦截器返回 Unimplemented" in linked
    for key in ("relay_return", "relay_inner"):
        note = quote_receiver.review_relay(observation(**{key: None}))
        assert note["events"] == ["dispatch_to_client"]
        assert "其拦截器返回" not in quote_receiver.describe(note)


def test_all_81_partial_middle_sections_including_success_after_failure():
    for statuses in product((None, "OK", _U), repeat=4):
        dispatch, received, returned, client = statuses
        v = observation(
            dispatch_return=dispatch, relay_inner=received, relay_return=returned, inner_client=client
        )
        note = quote_receiver.review_relay(v)
        expected = []
        if dispatch == _U:
            expected.append("method_to_dispatch")
        names = ["dispatch_to_relay", "relay_return", "relay_to_client"]
        matches = [name for idx, name in enumerate(names) if statuses[idx : idx + 2] == ("OK", _U)]
        if not matches and dispatch == "OK" and client == _U:
            matches = ["dispatch_to_client"]
        if client == "OK":
            matches.append("after_inner_client")
        assert note["events"] == expected + matches
        assert "GetQuote" in quote_receiver.describe(note)


@pytest.mark.parametrize(
    "field,value",
    [
        ("case", "client"),
        ("relay_tap", True),
        ("tap", 2),
        ("registered", "paymentservice"),
        ("http", 200),
        ("warning", 0),
        ("relay_inner", _U),
        ("relay_return", "OK"),
        ("inner_client", "OK"),
        ("method_return", _U),
        ("dispatch_return", _U),
        ("private", "details"),
        ("error", ""),
        ("rpcs", []),
    ],
)
def test_reject_drift_of_any_control_or_unapproved_detail(field, value):
    data = panel()
    data[2][field] = value
    with pytest.raises(ValueError):
        cart_relay.measure(data)


def test_three_verified_panels_and_explicit_output(monkeypatch, tmp_path, capsys):
    path = tmp_path / "relay.json"
    trials = iter([panel(), panel()[::-1], panel()])
    monkeypatch.setattr(cart_relay, "capture", lambda src: next(trials))
    args = ["--source", "unused", "--out", str(path), "--repeats", "3"]
    cart_relay.main(args)
    content = path.read_bytes()
    assert json.loads(content)["repeats"] == 3
    assert next(trials, None) is None
    with pytest.raises(SystemExit):
        cart_relay.main(args)
    assert path.read_bytes() == content
    bad = panel()
    bad[2]["error"] = "private"
    monkeypatch.setattr(cart_relay, "capture", lambda src: bad)
    other = tmp_path / "invalid.json"
    with pytest.raises(SystemExit):
        cart_relay.main(["--source", "unused", "--out", str(other)])
    assert not other.exists() and "private" not in capsys.readouterr().err
