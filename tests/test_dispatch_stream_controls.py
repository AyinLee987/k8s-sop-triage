"""No model package or command execution is needed to test the isolated intervention rules."""

from copy import deepcopy
from types import SimpleNamespace as Box

import pytest
from test_cart_stream import _ARGS, _plain
from test_dispatch_budget import _quote
from test_dispatch_draft_mixed import _mixed
from test_dispatch_shadow import _cart, _tools
from test_endpoint_dispatch import SECOND, _bad
from test_endpoint_query import query
from test_log_filter_guard import CONFLICT
from test_table_columns import _service
from test_table_dispatch import _prefix, _reduced
from test_trajectory_cost import result

from scripts import dispatch_stream_case as case
from scripts import dispatch_stream_controls as lab
from triage import dispatch_response, holmes_io


def _observe(messages, policy):
    original = deepcopy(messages)
    first = next(i for i, m in enumerate(messages) if m["role"] == "assistant")
    gate = case._Policy(messages[:first], policy=policy, **_ARGS)
    for i, m in enumerate(messages):
        if m["role"] != "assistant":
            continue
        draft = _plain({k: v for k, v in m.items() if k != "token_count"})
        before = draft.model_dump()
        gate.inspect_choices(Box(choices=[Box(message=draft)]))
        answer = gate.choose(messages[:i], draft, compacted=False, tools=_tools())
        assert holmes_io._same_json(before, draft.model_dump())
        if i != len(messages) - 1:
            assert answer is draft
    assert original == messages
    if answer is draft:
        assert gate.position is None
    else:
        assert gate.position is not None and not gate.active
        expected = dispatch_response.prepare(messages[:-1], draft, projections_only=policy == "fields")
        assert expected.state == "ready" and expected.positions == (gate.position,)
        assert holmes_io._same_json(expected.message.model_dump(), answer.model_dump())
        assert gate.choose(messages[:-1], draft, compacted=False, tools=_tools()) is draft
    return gate.position


@pytest.mark.parametrize("policy", ("fields", "all"))
@pytest.mark.parametrize(
    "kind,build,position",
    [
        ("table", lambda: _prefix([_service()], [_reduced()]), 1),
        ("address", lambda: _prefix([_bad()], [query(SECOND)]), 1),
        ("quote", _quote, 1),
        ("mixed", lambda: _mixed()[0], None),
        ("sibling", lambda: _prefix([_service()], [result(params=CONFLICT), _reduced()]), None),
        ("caller", _cart, None),
    ],
)
def test_only_one_isolated_selected_edit(kind, build, position, policy):
    expected = None if kind == "quote" and policy == "fields" else position
    assert _observe(build(), policy) == expected


@pytest.mark.parametrize("damage", ("id", "duplicate", "ok"))
def test_schedule_checks_each_original_id_and_keeps_the_handwritten_fixture(damage):
    request = _quote()[-1]
    second = deepcopy(request)
    second["tool_calls"][0]["id"] = "later"
    if damage == "duplicate":
        second = deepcopy(request)
    rows = [request, second]
    expected = deepcopy(rows)
    if damage == "id":
        expected[1]["tool_calls"][0]["id"] = "wrong"
    before = deepcopy(rows)
    env = case._Envelope(None, "original")
    if damage == "ok":
        env.prepare(rows, expected, True)
        assert env.schedule[-1] == "later"
    else:
        with pytest.raises(ValueError):
            env.prepare(rows, expected, False)
    assert rows == before


@pytest.mark.parametrize("arm", ("original", "unknown", "observe", "fields", "all"))
def test_factory_rejects_unsupported_modes_and_second_stream(arm):
    env = case._Envelope(None, arm)
    if arm not in ("original", "unknown"):
        gate = env.factory([], **_ARGS)
        assert type(gate) is (case.dispatch_shadow.ShadowStream if arm == "observe" else case._Policy)
    with pytest.raises(ValueError):
        env.factory([], **_ARGS)


@pytest.mark.parametrize("exists", (True, False))
def test_no_partial_cli_report_or_private_errors(monkeypatch, tmp_path, capsys, exists):
    def fail(*args):
        assert not exists
        raise RuntimeError("private tool text")

    monkeypatch.setattr(lab, "reproduce", fail)
    path = tmp_path / "out"
    if exists:
        path.write_bytes(b"initial")
    with pytest.raises(SystemExit) as stop:
        lab.main(
            ["--source", "src", "--jq", "cmd", "--printer", "p", "--cache-source", "file", "--out", str(path)]
        )
    assert stop.value.code == 2 and "private" not in capsys.readouterr().err
    if exists:
        assert path.read_bytes() == b"initial"
    else:
        assert not path.exists()
