"""Recovery at two different boundaries must not be inferred from a successful response."""

import json
from copy import deepcopy

import pytest
import test_quote_probe_dispatch as harness
from test_quote_linked import panel

from experiments.business import quote_recovery
from scripts import quote_recovery_trial as trial

logs = harness.logs
UN = "Unimplemented"


def controls():
    original, older = panel()
    success = original[-1]
    client = original[-2]
    sample = deepcopy(original)
    for name, template, actual in [
        ("recover_both", client, (UN, "OK", "OK")),
        ("recover_server", success, (UN, "OK", "OK")),
        ("recover_client", success, (UN, UN, UN)),
        ("recover_after", success, ("OK", UN, UN)),
    ]:
        extra = deepcopy(template)
        m, d, i = actual
        extra["observation"].update(case=name, method_return=m, dispatch_return=d, inner_client=i)
        sample.append(extra)
    return sample, older


def test_recovery_changes_the_explanation_without_changing_the_frontend(logs):
    sample, older = controls()
    before = deepcopy(sample)
    quote_recovery._validate(sample, older)
    report = trial.measure(harness.boundary()[0], logs, sample)
    assert report == trial.measure(harness.boundary()[0], logs, sample[::-1])
    assert sample == before
    assert report["dispatches"] == {"frontend": 44, "probes": 54}
    assert report["controls"] == {
        "failed": 7,
        "known_terminal": 5,
        "failed_with_recovery": 1,
        "first_event_guesses": 5,
        "first_event_not_terminal": 1,
        "successful": 4,
        "success_with_internal_failure": 3,
    }
    result = report["strategies"]

    def metrics(arm):
        return [(r["terminal"], r["complete"], r["reads"]) for r in result[arm]]

    assert metrics("first") == [(0, 0, 0), (0, 0, 7), (1, 3, 11), (1, 3, 11)]
    assert metrics("terminal") == [(0, 0, 0), (2, 1, 7), (4, 3, 12), (5, 6, 15)]
    assert metrics("separate") == [(0, 0, 0), (0, 2, 7), (0, 2, 14), (5, 7, 21)]
    assert metrics("combined") == [(0, 0, 0)] + [(5, 7, 7)] * 3
    for scores in result.values():
        for row in scores:
            assert row["terminal"] + row["unknown"] == 7
            assert row["incorrect"] == row["success_reads"] == 0
    for arm in ("combined", "separate"):
        full = result[arm][3]
        assert (full["events"], full["recovered"], full["other_receiver"]) == (6, 1, 2)
    assert result["terminal"][3]["recovered"] == 0
    for private in ["example-", "http.req", "recover_both", "paymentservice", "Unimplemented"]:
        assert private not in json.dumps(report)


@pytest.mark.parametrize("position", range(7, 11))
@pytest.mark.parametrize(
    "field",
    [
        "tap",
        "case",
        "method_return",
        "dispatch_return",
        "inner_client",
        "handled",
        "http",
        "rpcs",
        "error",
        "lines",
    ],
)
def test_recovered_controls_are_checked_including_successful_calls(position, field):
    sample, older = controls()
    row = sample[position]
    if field == "lines":
        row[field][0] += " "
    else:
        row["observation"][field] = True
    with pytest.raises(ValueError):
        quote_recovery._validate(sample, older)


def test_sharing_frontend_bytes_does_not_prove_equivalent_return_sequences(logs):
    sample, _ = controls()
    half = sample[7]
    assert half["lines"] == sample[3]["lines"]
    assert half["lines"] == sample[5]["lines"]
    outcomes = {}
    for name in ("first", "terminal", "combined"):
        session = trial.quote_probe_dispatch.Session(harness.boundary()[0], logs, half["lines"])
        _, trace = trial._investigate(session, trial.trial._reader(half), name)
        outcomes[name] = trace[-1][0]
    assert outcomes["first"]["events"] == ["method_return"]
    assert outcomes["first"]["recoveries"] == ["server"]
    assert outcomes["first"]["terminal"] == "unknown"
    assert outcomes["terminal"]["events"] == ["after_inner_client"]
    assert outcomes["terminal"]["recoveries"] == []
    assert outcomes["combined"]["events"] == ["method_return", "after_inner_client"]
    assert outcomes["combined"]["terminal"] == "after_inner_client"
    assert outcomes["combined"]["recoveries"] == ["server"]
