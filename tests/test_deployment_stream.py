"""One attached choice, a single supported host build and a fixed fixture backend."""

from types import SimpleNamespace as Box

import pytest
from test_cart_stream import _ARGS, _TOOLS, _plain
from test_deployment_fallback import _input
from test_dispatch_response import _WIRE

from scripts import deployment_stream_controls as lab
from triage import deployment_stream


def _guard(version="jq-1.6", **changes):
    return deployment_stream.DeploymentStream([], jq_version=version, **{**_ARGS, **changes})


def _inspect(guard, model):
    guard.inspect_choices(Box(choices=[Box(message=model)]))


@pytest.mark.parametrize("version", ["jq-1.6", "jq-1.7.1", "jq-1.8.1", None, True, "secret"])
@pytest.mark.parametrize("reverse", [True, False])
def test_preserve_sdk_input_and_select_at_most_once(version, reverse):
    guard = _guard(version)
    (msg,) = lab._batch(lab._fixed(False, reverse))
    model = _plain(msg)
    _inspect(guard, model)
    selected = guard.choose([], model, compacted=False, tools=_TOOLS)
    assert model.model_dump(**_WIRE) == msg
    if version in ("jq-1.6", "jq-1.7.1"):
        assert guard.position == 1 and selected is not model
        assert [selected.model_dump(**_WIRE)] == lab._batch(lab._fixed(True, reverse))
    else:
        assert guard.position is None and selected is model
    assert not guard.active and "secret" not in repr(vars(guard))
    _inspect(guard, model)
    assert guard.choose([], model, compacted=False, tools=_TOOLS) is model


@pytest.mark.parametrize(
    "case",
    ["changed", "skipped", "repeat", "old", "signed", "compacted", "unavailable", "ambiguous", "approval"],
)
def test_no_ambiguous_adoption(case):
    guard = _guard(**({"tool_decisions": []} if case == "approval" else {}))
    pending = _plain(_input())
    if case != "skipped":
        before = _plain(_input(cid="earlier" if case == "changed" else "one"))
        if case == "signed":
            before.tool_calls[0].function.thought_signature = "opaque"
        _inspect(guard, before)
    if case == "repeat":
        _inspect(guard, pending)
    tools = {"unavailable": [{"function": {"name": "absent"}}], "ambiguous": _TOOLS * 2}.get(case, _TOOLS)
    history = [{"role": "assistant", "content": "prior"}] if case == "old" else []
    assert guard.choose(history, pending, compacted=case == "compacted", tools=tools) is pending
    assert guard.position is None


@pytest.mark.parametrize("tamper", [False, True])
def test_preserve_prefix_including_already_issued_arguments(tamper):
    guard = _guard()
    first = _input(cid="first", jq_expr=".items[]")
    msg = _plain(first)
    _inspect(guard, msg)
    assert guard.choose([], msg, compacted=False, tools=_TOOLS) is msg
    history = [
        {**first, "token_count": 7},
        {"role": "tool", "name": "kubernetes_jq_query", "tool_call_id": "first", "content": "ok"},
    ]
    if tamper:
        history[0]["content"] = "changed"
    second = _plain(_input())
    _inspect(guard, second)
    result = guard.choose(history, second, compacted=False, tools=_TOOLS)
    assert (result is second) == tamper
    assert not guard.active


@pytest.mark.parametrize("field", ["jq_expr", "kind", "namespace", "label_selector", "extra", "id"])
def test_unchanged_fixture_only_at_shell_boundary(monkeypatch, field):
    monkeypatch.setattr(
        lab.lab.deployments.paged, "_capture", lambda *args: pytest.fail("unexpected invocation")
    )
    params = lab._fixed(False, True)
    other = {**params, field: "other"} if field != "id" else params
    with pytest.raises(ValueError):
        lab._read(Box(), "other" if field == "id" else "probes", other, params, [])


@pytest.mark.parametrize("exists", [False, True])
def test_exclusive_report_and_private_failures(monkeypatch, tmp_path, capsys, exists):
    def fail(*args):
        if exists:
            pytest.fail("report must not be replaced")
        raise RuntimeError("private")

    dest = tmp_path / "output"
    if exists:
        dest.write_bytes(b"untouched")
    monkeypatch.setattr(lab, "reproduce", fail)
    args = [s for name in ("source", "jq16", "jq171", "jq181", "cache-source") for s in ("--" + name, "fixed")]
    with pytest.raises(SystemExit) as err:
        lab.main([*args, "--out", str(dest)])
    data = capsys.readouterr()
    assert err.value.code == 2 and not data.out and "private" not in data.err
    assert (dest.read_bytes() == b"untouched") if exists else not dest.exists()
