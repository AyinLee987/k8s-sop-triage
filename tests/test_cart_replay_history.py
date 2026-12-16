"""Use a validated copy for evidence; retain the raw receipt for accounting and archive checks."""

import json
from copy import deepcopy

import pytest
from test_cart_exclusion_retry import sample
from test_cart_experiment import tagged
from test_cart_feedback_retry import _history
from test_cart_reply_guards import _page, _pair

from scripts import (
    cart_history_repro,
    trajectory_review,
    trajectory_timeline,
    turn_replay_repro,
)
from triage import cart_experiment, cart_feedback, holmes_io, trajectory, turn_replay
from triage.reviewer import packet


def _plain(*pages):
    return {**_history(*pages), "prompt_version": "v4"}


def _project(raw):
    return turn_replay.project(raw, trajectory.review(raw))["events"]


@pytest.mark.parametrize("alias", ["both", "messages", "conversation_history"])
def test_validated_projection_retains_the_original_history(alias):
    plain = _plain(sample())
    annotated = tagged()
    if alias != "messages":
        annotated["conversation_history"] = deepcopy(annotated["messages"])
    if alias == "conversation_history":
        del annotated["messages"]
    before = deepcopy(annotated)
    assert cart_feedback.KEY in holmes_io.history(annotated)[1]["content"]
    assert holmes_io.evidence_history(annotated) == holmes_io.history(plain)
    assert _project(plain) == _project(annotated)
    assert cart_history_repro.compare(plain, annotated)["prefix_checks"] == 2
    assert packet(trajectory.review(plain), "ticket") == packet(trajectory.review(annotated), "ticket")
    assert annotated == before


@pytest.mark.parametrize("damage", ["omitted", "wrong", "duplicate", "unnamed", "invalid_echo", "other_key"])
@pytest.mark.parametrize("reverse", [False, True])
def test_a_later_broken_header_cannot_take_away_an_earlier_page(damage, reverse):
    raw = tagged(sample(), _page(*_pair()))
    if reverse:
        raw["tool_calls"].reverse()
    early, later = (1, 0) if reverse else (0, 1)
    expected = _project(raw)
    assert expected[early]["cart_retry"]["action"] == "preview"
    reply = raw["messages"][3]
    original = reply["content"]
    if damage == "omitted":
        reply["content"] = _plain(sample(), _page(*_pair()))["messages"][3]["content"]
    elif damage == "wrong":
        reply["content"] = original.replace(cart_feedback._HINTS["quote"], cart_feedback._HINTS["ping"])
    elif damage == "duplicate":
        key = json.dumps(cart_feedback.KEY)
        reply["content"] = original.replace(key, key + ':"unknown",' + key)
    elif damage == "unnamed":
        reply.pop("name")
    elif damage == "invalid_echo":
        reply["content"] = original.replace("boutique", "other", 1)
    elif damage == "other_key":
        reply["content"] = original.replace(cart_feedback.KEY, "unrelated")
    events = _project(raw)
    assert events[early] == expected[early]
    assert events[later]["response"] == "conflict" and "cart_reply" not in events[later]
    assert cart_experiment.check(raw, cart_feedback.MODE)[0] == "invalid_cart_feedback"
    assert turn_replay_repro.check(raw)["prefix_checks"] == 3


def test_replay_is_local_even_when_the_original_archive_must_be_rejected():
    raw = tagged()
    before = _project(raw)
    raw["tool_calls"][0]["result"].update(status="error", data="other", params={})
    assert _project(raw) == before
    assert cart_experiment.check(raw, cart_feedback.MODE) == ("invalid_cart_feedback", None)


@pytest.mark.parametrize(
    "extra",
    [
        {cart_experiment.MODE: None},
        {cart_experiment.MODE: "other"},
        {"prompt_version": "v3"},
        {"log_feedback_mode": "other"},
        {"endpoint_feedback_mode": "other"},
    ],
)
def test_a_mixed_or_wrong_declaration_never_authorizes_a_cart_header(extra):
    raw = {**tagged(), **extra}
    (event,) = _project(raw)
    assert event["response"] == "conflict" and "cart_retry" not in event
    assert "cart_reply" not in event


def test_undeclared_headers_still_require_the_generic_strict_reader():
    raw = tagged()
    del raw[cart_experiment.MODE]
    assert holmes_io.evidence_history(raw) is raw["messages"]
    assert _project(raw)[0]["response"] == "conflict"


def test_unmodified_input_with_a_missing_required_hint_cannot_look_like_a_plain_reply():
    raw = _plain(sample())
    assert "cart_retry" in _project(raw)[0]
    raw[cart_experiment.MODE] = cart_feedback.MODE
    (event,) = _project(raw)
    assert event["response"] == "conflict" and "cart_reply" not in event
    assert event["cart_exclusion"]


def test_unrelated_non_hint_reply_unchanged():
    raw = _plain(_page("plain text"))
    old = _project(raw)
    raw[cart_experiment.MODE] = cart_feedback.MODE
    assert holmes_io.evidence_history(raw) == raw["messages"]
    assert _project(raw) == old


def test_grouped_results_and_private_notes_match_through_both_entry_points(tmp_path):
    path = tmp_path / "FL02-r1.json"

    def export(raw, name):
        # These local notes require the exact archived rows without a transport newline.
        result = raw["tool_calls"][0]["result"]
        reply = raw["messages"][1]
        body = result["data"]
        result["data"] = body.removeprefix("\n")
        reply["content"] = reply["content"].removesuffix(body) + result["data"]
        assert cart_experiment.check(raw, raw.get(cart_experiment.MODE))[0] is None
        path.write_text(json.dumps(raw), encoding="utf8")
        batch = tmp_path / name
        summary = trajectory_review.prepare(path, batch)
        timeline = trajectory_timeline.collect(path, include_queries=True)
        assert cart_feedback.KEY not in json.dumps(timeline)
        (file,) = (batch / "packets").iterdir()
        note = json.loads((batch / "local" / file.stem / "cart_retry.json").read_bytes())
        return summary, timeline, note, json.loads(file.read_bytes())["trace"]

    assert export(_plain(sample()), "a") == export(tagged(), "b")
