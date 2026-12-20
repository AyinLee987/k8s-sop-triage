"""Small synthetic transport for conditional interventional replay."""

from dataclasses import replace
from itertools import product

import pytest
from test_cart_decision_dispatch import logs as logs  # noqa: PLC0414
from test_cart_service_assist_dispatch import api as api  # noqa: PLC0414
from test_service_window_dispatch import Memory
from test_service_window_dispatch import memory as memory  # noqa: PLC0414

from scripts import cart_joint_replay as replay


class Transport(Memory):
    def send(self, api, original, expected, history, backend):
        if len(history) >= 2:
            return super().send(api, original, expected, history, backend)
        (req,) = expected["tool_calls"]
        assert expected == original and req["id"] == ("lookup" if history else "entry")
        worker = replay.cart.capture.coach_dispatch._worker(req)
        call = api.invoke(worker, history, trace_span=None)
        self.messages.extend([expected, call.to_llm_message()])
        history.append(call.to_client_dict())


def _session(api, reverse=False):
    return replay.window._Session(api, None, None, Transport(reverse), None)


def _run(api, logs, case, action, mode, ports, reverse=False):
    lines = replay.cart.logs_trial.retained._parse(logs, replay._wire(case), replay.cart.pages._POD)
    session = _session(api, reverse)
    _, entry, shown, route, outcome, cost = replay._run(session, logs, lines, action, mode, ports)
    return session, (lines, entry, shown, route, outcome, mode, cost)


def test_minimal_sets_cover_all_sixteen_truth_tables():
    sets = [set(), {"A"}, {"B"}, {"A", "B"}]
    for values in product((True, False), repeat=4):
        actual = [set() if s == "initial" else set(s) for s in replay.minimal(values)]
        for i, enabled in enumerate(sets):
            assert (enabled in actual) == (
                values[i] and not any(v and s < enabled for s, v in zip(sets, values, strict=True))
            )
    with pytest.raises(ValueError):
        replay.minimal([True, False, 0, True])


@pytest.mark.parametrize("action", replay.STRATEGIES)
@pytest.mark.parametrize("ports", [True, False])
def test_masked_rpc_changes_the_next_action(api, logs, action, ports):
    session, raw = _run(api, logs, "masked_mix", action, "slice_port", ports, True)
    row = replay._audit(*raw)
    if action == "narrow":
        assert row["pairs"] == 6 and row["service"] == "shippingservice" and row["reads"] == 3
        assert row["outcome"] == ("slice_port_difference" if ports else "review")
        assert len(session.history) == 4
    else:
        assert row["pairs"] == 9 and row["route"] == "ambiguous" and row["reads"] == 1
        assert row["outcome"] is None and len(session.history) == 2


def test_wrong_service_or_source_offsets_do_not_get_credit(api, logs):
    _, raw = _run(api, logs, "quote", "open", "aligned", True)
    lines, entry, shown, route, outcome, mode, cost = raw
    for damaged in (
        replace(route, service="currencyservice"),
        replace(route, witnesses=route.witnesses[:-1]),
    ):
        with pytest.raises(ValueError):
            replay._audit(lines, entry, shown, damaged, outcome, mode, cost)
    with pytest.raises(ValueError):
        replay._audit(lines, entry, shown[::-1], route, outcome, mode, cost)
    with pytest.raises(ValueError):
        replay._audit(lines, entry, shown, route, "selector_difference", mode, cost)


def test_all_cells_paired_without_counting_two_arrival_orders_twice(api, logs):
    cells = replay._arms(logs, api, lambda reverse: _session(api, reverse))
    assert len(cells) == 45 * 6
    report = replay.summarize(cells)
    assert report["minimal"]["open"] == report["minimal"]["decision"]
    assert {k: len(v) for k, v in report["minimal"]["open"].items()} == {
        "initial": 4,
        "A": 6,
        "B": 4,
        "AB": 6,
    }
    for name, counts in report["per_schedule"].items():
        assert counts["reads"] == (75 if name.startswith("narrow") else 95)
        assert counts.get("subset_only", 0) == (5 if name.startswith("narrow") else 0)
        assert counts["complete"] + counts.get("review", 0) + counts.get("not_reached", 0) == 20
    cells.popitem()
    with pytest.raises(ValueError):
        replay.summarize(cells)
