"""Original, approved and outdated final-text controls. No model or external I/O."""

from copy import deepcopy

import pytest
from test_cart_stream import _ARGS
from test_cart_write_timing import _GET, _ORDER, entry, front
from test_decision_observer import _inspect, _tools
from test_decision_preview_observer import _model
from test_dispatch_response import _Model

from scripts import cart_write_delivery as local
from scripts import cart_write_stream as trial
from triage import cart_write_qualification


def _prepare(confirm, *, kind="entry", **options):
    actor = local._Reviewed([], **{**_ARGS, **options}, confirm=confirm)
    history = [*entry(pod=trial._CART), *front(_GET, _ORDER, pod=trial._FRONT)]
    for i, row in enumerate(history):
        if row["role"] == "assistant":
            model = _model(row)
            _inspect(actor, model)
            assert actor.choose(history[:i], model, compacted=False, tools=_tools()) is model
            assert actor.draft is None
    return actor, history, _Model(role="assistant", content=trial._answer(kind), tool_calls=None)


def _final(actor, history, model, *, compacted=False, reason="stop"):
    _inspect(actor, model, reason=reason)
    return actor.choose(history, model, compacted=compacted, tools=None)


@pytest.mark.parametrize("choice", ["approved", "no", "one", "exception", "other", "stale", "old", "new"])
def test_only_full_pair_matches_and_only_one_turn(choice):
    before = trial._answer("entry")
    after = before.replace(trial._GROUP, local._REVISED)
    attempts = []

    def confirm(source, draft):
        attempts.append((source, draft))
        if choice == "exception":
            raise RuntimeError("private")
        if choice == "one":
            return 1
        if choice == "other":
            return "yes"
        if choice == "no":
            return False
        a = before.replace("208", "209") if choice in ("old", "stale") else before
        b = after.replace("208", "209") if choice in ("new", "stale") else after
        return (source, draft) == (a, b)

    actor, history, model = _prepare(confirm)
    saved = deepcopy(history)
    changed = _final(actor, history, model)
    assert attempts == [(before, after)]
    assert (changed is not model) == (choice == "approved")
    assert changed.content == (after if choice == "approved" else before)
    assert history == saved and model.content == before
    assert actor._confirm is None and not actor.active
    assert all(s not in repr(vars(actor)) for s in (trial._CART, "private", "208", local._REVISED))
    assert _final(actor, history, model) is model and len(attempts) == 1 and actor.draft is None


def test_a_different_claim_can_have_exactly_the_same_summary():
    _, history, model = _prepare(None)
    original = model.model_dump(exclude_defaults=True, exclude_unset=True, exclude_none=True)
    changed = dict(original, content=original["content"].replace("208–394", "209–395"))
    a, b = [cart_write_qualification.preview(history, row) for row in (original, changed)]
    assert a.content != b.content and a.summary == b.summary


@pytest.mark.parametrize(
    "mode", ["wire", "full", "both", "raw", "empty", "reasoning", "copy", "mutate", "foreign"]
)
def test_trusted_sdk_must_agree_with_both_serialized_views(mode):
    class Model(_Model):
        def model_dump(self, **kwargs):
            row = super().model_dump(**kwargs)
            if mode == "both" or (mode == "wire" and kwargs) or (mode == "full" and not kwargs):
                row["content"] = trial._answer("entry")
            return row

        def model_copy(self, **kwargs):
            result = super().model_copy(**kwargs)
            if mode == "foreign":
                return _Model(**vars(result))
            if mode == "copy":
                result.content = self.content
            if mode == "mutate":
                result.provider_specific_fields = {"new": "private"}
            return result

    seen = []
    actor, history, base = _prepare(lambda *args: seen.append(1) or True)
    model = Model(**vars(base))
    if mode in {"wire", "full", "both", "raw"}:
        model.content = "unrelated answer"
    if mode == "reasoning":
        model.reasoning_content = "private"
    if mode == "empty":
        model.tool_calls = []
    before = deepcopy(vars(model))
    assert _final(actor, history, model) is model
    assert seen == ([1] if mode in {"copy", "mutate", "foreign"} else [])
    assert vars(model) == before and not actor.draft


@pytest.mark.parametrize("mode", ["content", "cache", "history", "decision", "model"])
def test_refresh_all_inputs_after_local_review(mode):
    seen = []

    def confirm(*_):
        seen.append(1)
        if mode == "content":
            model.content = model.content.replace("394", "395")
        if mode == "cache":
            history[0]["token_count"] += 1
        if mode == "history":
            history[-1]["content"] += " "
        if mode == "decision":
            history[0]["tool_calls"][0]["id"] = "other"
        if mode == "model":
            model.thought_signature = "private"
        return True

    actor, history, model = _prepare(confirm)
    history[0]["token_count"] = 3
    assert _final(actor, history, model) is model and seen == [1] and not actor.draft


@pytest.mark.parametrize("mode", ["second", "scalar", "qualified", "compared", "compaction", "resume", "cut"])
def test_no_confirmation_for_manual_or_unverified_answer(mode):
    calls = []
    actor, history, model = _prepare(
        lambda *_: calls.append(1) or True, kind=mode, iteration_offset=int(mode == "resume")
    )
    selected = _final(
        actor, history, model, compacted=mode == "compaction", reason="length" if mode == "cut" else "stop"
    )
    assert selected is model and not calls and actor.draft is None


@pytest.mark.parametrize("case", ["new", "private", "exists"])
def test_cli_cannot_read_review_answers_or_overwrite_existing_output(monkeypatch, tmp_path, capsys, case):
    out = tmp_path / "aggregate.json"
    args = ["--source", ".", "--logs-source", ".", "--cache-source", ".", "--out", str(out)]
    calls = []

    def fake(*_):
        calls.append(1)
        if case == "private":
            raise ValueError("sensitive draft content")
        return {"per_arm": {"accept": {"changed": 8}}}

    monkeypatch.setattr(local, "reproduce", fake)
    if case == "exists":
        out.write_bytes(b"kept")
    if case == "new":
        local.main(args)
        assert out.is_file() and calls == [1]
    else:
        with pytest.raises(SystemExit) as result:
            local.main(args)
        assert result.value.code == 2
        assert (out.read_bytes() == b"kept" and not calls) if case == "exists" else not out.exists()
    stdout, stderr = capsys.readouterr()
    assert "sensitive draft" not in stdout + stderr
