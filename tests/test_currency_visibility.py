"""Only observable probe timings may split otherwise identical request histories."""

from copy import deepcopy

import pytest
import test_currency_pause as fixtures

from experiments.business import currency_pause as pause
from experiments.business import currency_visibility as visibility

node26 = fixtures.node26


def _fixture():
    schedules = []
    for d, w in [*((d, 210) for d in range(211)), *((210, w) for w in range(210))]:
        # Closed-form timings are independent of the FIFO enumeration in the verifier.
        moved = int(d > 105 and w == 210)
        observed = (106 if moved else 108) if w == 210 else max(1, w - 104)
        schedules.append(
            {
                "delivery_ms": d,
                "worker_ready_ms": w,
                "enqueue_ms": [d, d],
                "probes": [
                    {"elapsed_ms": observed, "client_elapsed_ms": [211 + moved, 212 + moved]},
                    {"elapsed_ms": 108, "client_elapsed_ms": [211, 212]},
                ],
            }
        )
    return schedules


def test_pinned_handlers_reproduce_the_expected_schedule_set_without_changing_baseline(
    node26, tmp_path, monkeypatch
):
    fixtures.pin(tmp_path, monkeypatch)
    extended = pause.run(tmp_path, sweep=True)
    schedules = extended.pop("schedules")
    assert extended == pause.run(tmp_path)
    assert schedules == sorted(_fixture(), key=lambda case: (case["delivery_ms"], case["worker_ready_ms"]))
    result = visibility.run(tmp_path)
    assert result["schedules"] == 421 and result["sweep_executions"] == 1263
    assert result["first_request"] == visibility.analyse(schedules)


def test_probe_delay_uncertainty_restores_all_admissible_splits():
    schedules = _fixture()
    before = deepcopy(schedules)
    r = visibility.analyse(schedules)
    assert r == visibility.analyse(schedules[::-1])
    assert schedules == before
    assert r["baseline"] == r["handler_start_only"] == r["unknown_probe_delivery"]["slow_108_ms"]
    assert r["baseline"]["distinct_splits"] == 211
    probe = r["immediate_probe"]
    assert probe["changed_originals"] == 105
    assert probe["by_schedule"] == {"ambiguous": 211, "before_queue_entry": 210}
    assert probe["one_ms"]["after_entry_ms"] == [0, 0] and probe["one_ms"]["schedules"] == 106
    assert probe["slow_108_ms"]["after_entry_ms"] == [105, 210] and probe["slow_108_ms"]["schedules"] == 106
    assert probe["shifted_106_ms"]["before_entry_ms"] == [106, 210]
    assert r["late_probe"] == {"delivery_ms": 105, "observed_108_ms": 421, "changed_originals": 0}


def test_direct_enqueue_identifies_first_request_split_but_not_worker_history():
    r = visibility.analyse(_fixture())
    assert r["same_attempt_enqueue"] == {
        "observations": 211,
        "by_schedule": {"before_queue_entry": 211, "after_queue_entry": 1, "both": 209},
    }
    assert r["enqueue_at_210"]["schedules"] == 211 and r["enqueue_at_210"]["location"] == "before_queue_entry"
    assert r["enqueue_at_zero"]["schedules"] == 1 and r["enqueue_at_zero"]["location"] == "after_queue_entry"


@pytest.mark.parametrize(
    "field",
    [
        "duplicate",
        "missing",
        "extra",
        "shift",
        "probe",
        "swapped",
        "bool",
        "arrival",
        "case",
        "worker",
        "float",
        "probes",
    ],
)
def test_partial_or_tampered_schedules_never_change_denominator(field):
    s = _fixture()
    if field == "duplicate":
        s[-1] = s[0]
    if field == "missing":
        s.pop()
    if field == "extra":
        s.append(s[-1])
    if field == "shift":
        s[110]["probes"][0]["client_elapsed_ms"] = [211, 212]
    if field == "probe":
        s[0]["probes"][1]["elapsed_ms"] = 1
    if field == "swapped":
        s[-1]["probes"].reverse()
    if field == "bool":
        s[0]["delivery_ms"] = False
    if field == "arrival":
        s[0]["enqueue_ms"][0] = False
    if field == "case":
        s[0]["answer"] = "worker"
    if field == "worker":
        s[0]["worker_ready_ms"] = 0
    if field == "float":
        s[0]["probes"][0]["client_elapsed_ms"][0] = 211.0
    if field == "probes":
        s[0]["probes"] = None
    with pytest.raises(ValueError):
        visibility.analyse(s)
