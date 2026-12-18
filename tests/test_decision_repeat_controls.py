"""Changing state and a later repeated read are independent of the original correction receipt."""

import json
from copy import deepcopy
from itertools import product
from pathlib import Path
from types import SimpleNamespace as Box

import pytest
from test_decision_correction import _walk
from test_endpoint_dispatch import CORRECT, SECOND, _bad
from test_endpoint_query import query
from test_tool_localization_query import _raw

from scripts import decision_repeat_controls as trial
from triage import tool_evidence

_PRINTER = Path(__file__).resolve().parents[1] / "experiments/tableprinter/printer.json"


@pytest.mark.parametrize("kind", ["services", "endpointslices"])
@pytest.mark.parametrize("omit", [False, True])
def test_late_request_was_fixed_before_any_arm_or_state(kind, omit):
    entries = [item for item in trial.tables._load(_PRINTER) if item["kind"] == kind]
    assert len(entries) == 6
    seen = []
    for items in (entries[:3], entries[3:]):
        before = deepcopy(items)
        original = trial._batches(items, omit, False)
        changed = trial._batches(items, omit, True)
        assert original[0] == changed[0] and original[2] == changed[2]
        assert original[1]["tool_calls"][0] == changed[1]["tool_calls"][0]
        earlier = changed[1]["tool_calls"][1]["function"]
        late = original[2]["tool_calls"][0]["function"]
        assert tool_evidence.parameters_match(
            earlier["name"], json.loads(earlier["arguments"]), json.loads(late["arguments"])
        ) is (kind == "services")
        assert (earlier == late) == (kind == "services" and not omit)
        assert (original[1] == changed[1]) == (kind == "endpointslices")
        assert items == before
        seen.append(late)
    assert seen[0] == seen[1]


@pytest.mark.parametrize("early,late,adopt,fresh", list(product((True, False), repeat=4)))
def test_stale_and_lost_evidence_never_count_as_fresh(early, late, adopt, fresh):
    args = (adopt, early, late, fresh)
    if not adopt and not fresh:
        with pytest.raises(ValueError):
            trial._score(*args, False, 4)
        return
    result = trial._score(*args, fresh and late, 4 + int(fresh))
    assert result["late_refused"] + result["late_fresh"] == 1
    assert result["early_complete"] == int(adopt and early)
    assert result["late_complete"] == int(fresh and late)
    assert result["lost_new"] + result["stale_after_loss"] + result["unknown_after_stable"] == int(not fresh)
    with pytest.raises(ValueError):
        trial._score(*args, not (fresh and late), 4 + int(fresh))
    with pytest.raises(ValueError):
        trial._score(*args, fresh and late, 5 - int(fresh))


@pytest.mark.parametrize(
    "damage", ["turn", "kind", "issued", "receipt", "latest", "coverage", "adopted", "ok"]
)
def test_third_turn_cannot_replace_the_second_turn_receipt(damage):
    actor = Box(
        observed=4,
        position=2,
        latest={"turn": 4, "state": "answer"},
        adopted={"turn": 2, "position": 2, "issued": 4, "kind": "table_fields", "receipt": "nonempty"},
        evidence={"scope": "page", "state": "partial", "rows": 2, "populated": 1},
    )
    if damage in actor.adopted:
        actor.adopted[damage] = None
    if damage == "latest":
        actor.latest["turn"] = 3
    if damage == "coverage":
        actor.evidence.update(state="complete", populated=2)
    if damage == "adopted":
        actor.adopted = None
    if damage == "ok":
        trial._verify_guard(actor, True, False)
    else:
        with pytest.raises(ValueError):
            trial._verify_guard(actor, True, False)


def _read(has_ips):
    return query(CORRECT, [{"peers": ["192.0.2.9"] if has_ips else []} for _ in range(10)])


@pytest.mark.parametrize("early,late", list(product((True, False), repeat=2)))
def test_later_matching_request_has_its_own_facts(early, late):
    original = _raw([_bad()], [query(SECOND)], [_read(late)])["messages"]
    actual = _raw([_bad()], [_read(early)], [_read(late)])["messages"]
    actor, steps = _walk([*original[:-4], *actual[-4:]], "fields")
    assert steps == [False, True, False, False]
    assert actor.adopted["issued"] == 2
    assert actor.evidence == {
        "scope": "slices",
        "rows": 10,
        "populated": 10 * int(early),
        "state": "complete" if early else "missing",
    }
    (later,) = actor.latest["recheck"]["last"]
    assert later["issued"] == 3 and later["state"] == "nonempty"
    assert later["evidence"] == {
        "scope": "slices",
        "rows": 10,
        "populated": 10 * int(late),
        "state": "complete" if late else "missing",
    }
    assert later["evidence"] is not actor.evidence


@pytest.mark.parametrize("exists", [False, True])
def test_cli_does_not_overwrite_or_leak(tmp_path, capsys, monkeypatch, exists):
    def fail(*args):
        assert not exists
        raise ValueError("private message")

    monkeypatch.setattr(trial, "reproduce", fail)
    path = tmp_path / "output"
    if exists:
        path.write_bytes(b"preserve")
    with pytest.raises(SystemExit) as stop:
        trial.main(
            ["--source", "a", "--cache-source", "b", "--jq", "c", "--printer", "d", "--out", str(path)]
        )
    assert stop.value.code == 2 and "private" not in capsys.readouterr().err
    assert path.read_bytes() == b"preserve" if exists else not path.exists()
