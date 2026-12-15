"""Business outcomes and mechanism conclusions need different evidence."""

import copy
import json

import pytest

from experiments.business import cart_evidence as evidence
from experiments.business import cart_race as lab
from triage.cart_reconcile import inspect


def _cache(case, initial=2, delta=1):
    raw, paid, mid, final = lab._model(case, initial, delta)
    rows = [
        {"op": op, "action": action, "version": v, "quantity": q, "delta": d, "lines": int(bool(q))}
        for op, action, v, q, d in raw
    ]
    return rows, paid, mid, final


def sample(code, initial=2, quantity=1):
    delta = quantity + initial if code == "larger" else quantity
    rows, paid, mid, final = _cache(code, initial, delta)
    routes, seq = lab.request_order(code != "serial")
    return {
        "case": code,
        "cache": rows,
        "pages": [initial, mid, final],
        "paid_units": paid,
        "rpc": lab.returns(mid, final),
        "http": {"added": [initial, delta], "routes": [" ".join(route) for route in routes], "sequence": seq},
    }


def batch():
    orders = [sample(code, first, delta) for code in lab.GATES for first, delta in lab.PAIRS]
    return {"orders": len(orders), "revision": evidence.REVISION, "samples": orders}


def test_late_rpc_return_hides_both_lost_add_and_stale_write():
    fresh, stale, larger = map(sample, ["CDEAB", "ACDEB", "larger"])
    assert fresh["rpc"] == stale["rpc"] == larger["rpc"]
    assert fresh["http"] == stale["http"] and stale["pages"] == larger["pages"]
    assert evidence._legacy(stale["rpc"]) == ("readded", "readded")
    included, lost = map(sample, ["ABCDE", "ACBDE"])
    assert all(included[k] == lost[k] for k in ("rpc", "http", "pages"))
    assert (included["paid_units"], lost["paid_units"]) == (3, 2)
    assert evidence._legacy(lost["rpc"]) == ("keep", "insufficient_evidence")


def test_effective_diagnosis_does_not_need_a_schedule_or_the_labs_answer_key():
    def decision(case):
        rows, paid, mid, final = _cache(case)
        return inspect(complete=True, initial=2, added=1, paid=paid, final=final, middle=mid, cache=rows)

    for code, mechanism, effect, diff in (
        ("CADEB", "stale_add_write", "excess", 2),
        ("ACBDE", "cleared_after_order_read", "missing", -1),
        ("CDEAB", "added_to_empty_cart", "balanced", 0),
        ("ABCDE", "included_in_order", "balanced", 0),
    ):
        diagnosis = decision(code)
        assert (diagnosis.mechanism, diagnosis.effect, diagnosis.balance) == (mechanism, effect, diff)
        assert diagnosis.cache_events == (5, 6, 7, 8, 9, 10)
        assert diagnosis.next_check is None


def test_quantity_violation_survives_incomplete_or_conflicting_cache_without_attribution():
    rows, _, _, _ = _cache("ACDEB")
    values = {"complete": True, "initial": 2, "added": 1, "paid": 2, "final": 3}
    result = inspect(**values)
    assert result.balance == 2 and not result.mechanism and result.next_check == "cache_versions"
    assert inspect(**values, cache=rows).next_check == "intermediate_read"
    cases = [rows[:-1], rows[:5] + rows[4:], [*rows[:4], *reversed(rows[4:])]]
    for number, replacement in (
        (1, {"delta": True}),
        (3, {"version": 0}),
        (4, {"version": 2}),
        (6, {"op": "add"}),
        (7, {"quantity": 1}),
        (8, {"quantity": 1}),
        (8, {"delta": 3}),
        (9, {"extra": "private"}),
    ):
        changed = copy.deepcopy(rows)
        changed[number].update(replacement)
        cases.append(changed)
    for cache in cases:
        finding = inspect(**values, middle=0, cache=cache)
        assert finding.effect == "excess" and finding.balance == 2
        assert finding.next_check == "verify_cache_scope" and not finding.mechanism and not finding.cache_events


def test_partial_coverage_or_malformed_counts_cannot_establish_a_loss():
    args = {"complete": True, "initial": 2, "added": 1, "paid": 2, "final": 0}
    for bad in (
        {"complete": 1},
        {"complete": False},
        {"paid": None},
        {"initial": 0},
        {"added": True},
        {"final": False},
        {"paid": 0},
        {"final": -1},
        {"final": "0"},
    ):
        finding = inspect(**{**args, **bad})
        assert finding.next_check and finding.balance is None and not finding.effect
    unexpected = inspect(complete=True, initial=2, added=2, paid=3, final=1)
    assert unexpected.balance == 0 and unexpected.effect == "unexpected_split" and not unexpected.mechanism


def test_audit_compares_the_same_witnesses_in_any_order(tmp_path):
    data = batch()
    report = evidence.audit(data)
    assert report["groups"] == {
        "added_to_empty_cart": 15,
        "included_in_order": 3,
        "cleared_after_order_read": 6,
        "stale_add_write": 12,
    }
    assert report["views"] == {
        "rpc": (3, 3, 36),
        "http": (15, 9, 30),
        "pages": (21, 3, 9),
        "receipt": (24, 0, 0),
    }
    assert report["legacy"]["readded", "readded", "excess"] == 6
    data["samples"].reverse()
    assert evidence.audit(data) == report
    source = tmp_path / "trial.json"
    out = tmp_path / "audit.md"
    source.write_text(json.dumps(data), encoding="utf8")
    evidence.main([str(source), "--out", str(out)])
    assert out.read_text(encoding="utf8") == evidence.markdown(report)
    with pytest.raises(SystemExit):
        evidence.main([str(source), "--out", str(out)])
    data["samples"][0] = data["samples"][1]
    with pytest.raises(ValueError, match="duplicate"):
        evidence.audit(data)


def test_changed_session_coverage_or_wrong_cache_profile_blocks_reporting():
    original = sample("ACDEB")
    for change in [
        {"case": "CADEB"},
        {"paid_units": 1},
        {"pages": [2, 0, 1]},
        {"http": sample("serial")["http"]},
        {"rpc": sample("ABCDE")["rpc"]},
        {"cache": sample("larger")["cache"]},
        {"identity": "private"},
    ]:
        with pytest.raises(ValueError):
            evidence._checked({**original, **change})
