import pytest

from scripts import skip_live_audit as a


def proof():
    return {
        "initial": "a" * 64,
        "final": "a" * 64,
        "begin": 1000,
        "end": 1180,
        "connections": {"missing": "timeout"},
    }


def test_missing_and_wrong_scope():
    assert a.measurement(proof(), 1000, 1180) == (None, {"type": "missing"})
    for key, value in (
        ("final", "b" * 64),
        ("end", 1300),
        ("begin", 988),
        ("connections", {"version": 3}),
    ):
        with pytest.raises(ValueError):
            a.measurement({**proof(), key: value}, 1000, 1180)


def test_invalid_diagnostics_cannot_supply_a_direction(monkeypatch):
    def reject(*args):
        raise ValueError

    monkeypatch.setattr(a.old.meter, "diagnostics", reject)
    monkeypatch.setattr(a.old, "margins", lambda *args: {"lag": 2})
    raw = {**proof(), "connections": {"version": 4}}
    assert a.measurement(raw, 1000, 1180) == (
        None,
        {"type": "unverified", "margins": {"lag": 2}},
    )
    monkeypatch.setattr(
        a.old.meter, "diagnostics", lambda *args: {"bins": {"emailservice": {}}}
    )
    with pytest.raises(ValueError):
        a.measurement(raw, 1000, 1180)


def test_late_or_short_lead_cannot_count_but_identity_still_required():
    cp = {"version": 4, "verification_s": 3, "lead_s": 4}
    raw = {**proof(), "connections": cp}
    assert a.measurement(raw, 1000, 1180) == (
        None,
        {"type": "unverified", "reason": "entry_timing"},
    )
    with pytest.raises(ValueError):
        a.measurement({**raw, "final": "b" * 64}, 1000, 1180)


@pytest.mark.parametrize("name", ["emailservice", "checkoutservice"])
def test_new_endpoints(name):
    healthy = {name: {"fast": 10, "slow": 0}}
    incident = {name: {"fast": 0, "slow": 10}}
    assert a.old.route([name], {"healthy": healthy, "incident": None}) is None
    assert a.old.route([name], {"healthy": healthy, "incident": incident}) == [
        name,
        "path",
    ]
    assert (
        a.old.route(
            [name, "currencyservice"], {"healthy": healthy, "incident": incident}
        )
        is None
    )
    incident[name]["slow"] = 9
    assert a.old.route([name], {"healthy": healthy, "incident": incident}) is None
