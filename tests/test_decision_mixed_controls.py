"""A tool receipt and its independent field score must be kept distinct."""

import json
from types import SimpleNamespace

import pytest

from scripts import dispatch_stream_controls as lab


def _guard(kind, adopt):
    return SimpleNamespace(
        observed=3,
        latest={"state": "answer", "turn": 3},
        position=2 if adopt else None,
        adopted={"turn": 2, "position": 2, "issued": 4, "kind": kind, "receipt": "nonempty"} if adopt else None,
    )


@pytest.mark.parametrize("kind", ["address_field", "table_fields"])
@pytest.mark.parametrize(
    "field,value",
    [
        ("position", 1),
        ("turn", 3),
        ("issued", 3),
        ("issued", True),
        ("receipt", "empty"),
        ("receipt", "awaiting"),
        ("receipt", "unverified"),
        ("kind", "caller_ports"),
        ("raw", "private"),
    ],
)
def test_reject_wrong_nonempty_coordinates(kind, field, value):
    guard = _guard(kind, True)
    lab._receipt(guard, kind, True)
    guard.adopted[field] = value
    with pytest.raises(ValueError):
        lab._receipt(guard, kind, True)


@pytest.mark.parametrize("adopt", [True, False])
@pytest.mark.parametrize(
    "field,value",
    [
        ("position", 1),
        ("observed", 2),
        ("latest", {"turn": 3, "state": "tools"}),
        ("latest", {"turn": 2, "state": "answer"}),
    ],
)
def test_requires_terminal_check(adopt, field, value):
    kind = "address_field"
    guard = _guard(kind, adopt)
    lab._receipt(guard, kind, adopt)
    setattr(guard, field, value)
    with pytest.raises(ValueError):
        lab._receipt(guard, kind, adopt)


@pytest.mark.parametrize("kind", ["address_field", "table_fields", "quote_log"])
def test_held_cannot_be_scored_as_a_correction(kind):
    guard = _guard(kind, False)
    lab._receipt(guard, kind, False)
    guard.adopted = _guard(kind, True).adopted
    with pytest.raises(ValueError):
        lab._receipt(guard, kind, False)


@pytest.mark.parametrize(
    "kind,name,missing,second",
    [
        ("services", "service_missing", "frontend 80,443 <none>", "internal 9000 backend"),
        ("endpointslices", "slice_missing", "edge-a <none>", "edge-b frontend"),
    ],
)
def test_sibling_is_not_target_evidence(kind, name, missing, second):
    data = {"count": 2, "rows": [missing, second]}
    record = (None, None, {"result": {"status": "success", "data": json.dumps(data)}})
    group = [{"case": name, "kind": kind}]
    assert lab._score(group, "follow", record, True) is False


@pytest.mark.parametrize("flag", [False, True])
def test_new_guard_is_opt_in(monkeypatch, tmp_path, flag):
    def reproduce(*args, **kwargs):
        assert kwargs == ({"field_correction": True} if flag else {})
        return {"per_schedule": {}}

    monkeypatch.setattr(lab, "reproduce", reproduce)
    out = tmp_path / "out"
    args = ["--source", "x", "--jq", "y", "--printer", "z", "--cache-source", "w", "--out", str(out)]
    lab.main(args + (["--field-correction"] if flag else []))
    assert json.loads(out.read_bytes()) == {"per_schedule": {}}
