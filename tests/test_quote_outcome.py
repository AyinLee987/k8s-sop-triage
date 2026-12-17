"""Direct quote return chains, including recoveries, absent callbacks and dropped observations."""

from collections import Counter, defaultdict
from itertools import product

import pytest

from triage import quote_outcome, quote_receiver

_U = "Unimplemented"
_OK = "OK"
_SHIP = "shippingservice"
_OTHER = ("paymentservice", "recommendationservice")
_SCOPE = {"bound": True, "single": True, "tap": 1}
_FIELDS = ("registered", "intercepted", "handled", "method_return", "dispatch_return", "inner_client", "caller")
_CLIENT = ("dispatch_to_client", "after_inner_client")
# Callback positions are fixed before masking. A missing measurement does
# not remove a position. With no dispatch there is no measured predecessor
# for the inner client, even when another registered service is known.
_PATHS = (
    (_SHIP, 1, 1, ("method_return", "method_to_dispatch", *_CLIENT)),
    (_SHIP, 1, 0, ("without_method", *_CLIENT)),
    *((peer, 0, 0, ("unknown", "after_inner_client")) for peer in (_SHIP, *_OTHER)),
)


def _worlds():
    for peer, intercepted, handled, path in _PATHS:
        for returns in product((_OK, _U), repeat=len(path)):
            # In complete worlds the terminal run starts immediately after
            # the last success, or at the first observation if none succeeded.
            last_ok = max((i for i, code in enumerate(returns) if code == _OK), default=-1)
            answer = (*path, "none")[last_ok + 1]
            absent = (None,) * (4 - len(path))
            yield (peer, intercepted, handled, *absent, *returns), answer


def _project(world):
    for mask in product((False, True), repeat=6):
        yield tuple(None if hide else v for hide, v in zip((*mask, False), world, strict=True))


def _buckets():
    buckets = defaultdict(set)
    for world, answer in _worlds():
        for observation in _project(world):
            buckets[observation].add(answer)
    return buckets


def _view(observation):
    return {**_SCOPE, **dict(zip(_FIELDS, observation, strict=True))}


def test_all_projections_are_grouped_by_observation_not_world():
    worlds = list(_worlds())
    projections = [obs for world, _ in worlds for obs in _project(world)]
    buckets = _buckets()
    assert len({world for world, _ in worlds}) == len(worlds) == 36
    assert len(projections) == 2304
    assert len(buckets) == len(set(projections)) == 576
    assert sum(len(outcomes) > 1 for outcomes in buckets.values()) == 132
    assert sum(outcomes == {"unknown"} for outcomes in buckets.values()) == 12
    # Query once per distinct input. Any concrete answer must be true for
    # *every* underlying world, even one in which an earlier error recovered.
    counts = Counter()
    for observation, outcomes in buckets.items():
        view = _view(observation)
        note = quote_outcome.inspect(view)
        assert view == _view(observation)
        assert isinstance(note, dict)
        expected = next(iter(outcomes)) if len(outcomes) == 1 else "unknown"
        assert note["terminal"] == expected, (observation, outcomes)
        assert note["events"] == quote_receiver.review(view)["events"]
        assert note["recoveries"] == [
            stage
            for i, stage in enumerate(("server", "between", "client"), 3)
            if observation[i : i + 2] == (_U, _OK)
        ]
        if expected not in ("none", "unknown"):
            assert expected in note["events"]
        counts[note["terminal"]] += 1
    assert counts == {
        "none": 288,
        "unknown": 144,
        "after_inner_client": 96,
        "dispatch_to_client": 28,
        "method_to_dispatch": 8,
        "method_return": 8,
        "without_method": 4,
    }


def test_drop_one_measurement_cannot_create_or_change_a_concrete_answer():
    answers = {k: quote_outcome.inspect(_view(k))["terminal"] for k in _buckets()}
    edges = 0
    for obs, answer in answers.items():
        for i, value in enumerate(obs[:-1]):
            if value is not None:
                less = (*obs[:i], None, *obs[i + 1 :])
                assert answers[less] in ("unknown", answer), (obs, less)
                edges += 1
    assert edges == 1944


def test_all_incompatible_counter_and_return_combinations_are_rejected():
    buckets = _buckets()
    counter, code = (None, 0, 1), (None, _OK, _U)
    rejected = 0
    for obs in product((None, _SHIP, *_OTHER), counter, counter, code, code, code, (_OK, _U)):
        if obs not in buckets:
            assert quote_outcome.inspect(_view(obs)) is None, obs
            rejected += 1
    assert rejected == 1368


@pytest.mark.parametrize(
    ("returns", "terminal", "events"),
    [
        ((_U, _OK, _U, _U), "dispatch_to_client", ["method_return", "dispatch_to_client"]),
        ((_U, None, _U, _U), "unknown", ["method_return"]),
        ((_U, _U, _OK, _U), "after_inner_client", ["method_return", "after_inner_client"]),
        ((_OK, _U, None, _U), "unknown", ["method_to_dispatch"]),
        ((_OK, _U, _U, _OK), "none", ["method_to_dispatch"]),
    ],
)
def test_observed_errors_survive_recovery_or_a_gap(returns, terminal, events):
    note = quote_outcome.inspect(_view((_SHIP, 1, 1, *returns)))
    assert (note["terminal"], note["events"]) == (terminal, events)


def test_missing_method_log_does_not_prove_the_callback_was_skipped():
    view = _view((_SHIP, 1, 0, None, _U, _U, _U))
    assert quote_outcome.inspect(view)["terminal"] == "without_method"
    assert quote_outcome.inspect({**view, "handled": None})["terminal"] == "unknown"
    for peer in _OTHER:
        unregistered = _view((peer, 0, 0, None, None, _U, _U))
        assert quote_outcome.inspect(unregistered)["terminal"] == "unknown"
        assert quote_outcome.inspect({**unregistered, "inner_client": _OK})["terminal"] == "after_inner_client"


@pytest.mark.parametrize(
    "change",
    [
        {"bound": False},
        {"bound": 1},
        {"single": False},
        {"single": 1},
        {"tap": None},
        {"tap": True},
        {"tap": 0},
        {"tap": 2},
        {"handled": True},
        {"intercepted": -1},
        {"registered": "frontend"},
        {"method_return": ""},
        {"dispatch_return": "Unavailable"},
        {"inner_client": []},
        {"caller": None},
        {"case": "handler"},
        {"terminal": "method_return"},
        {"relay_tap": 1, "relay_inner": _U, "relay_return": _U},
    ],
)
def test_scope_and_schema_fail_closed_even_if_the_caller_succeeded(change):
    view = _view((_SHIP, 1, 1, _U, _U, _OK, _OK))
    assert quote_outcome.inspect({**view, **change}) is None


def test_missing_fields_are_not_explicit_null_observations():
    view = _view((None, None, None, None, None, None, _U))
    assert quote_outcome.inspect(view)["terminal"] == "unknown"
    for k in view:
        assert quote_outcome.inspect({name: value for name, value in view.items() if name != k}) is None
