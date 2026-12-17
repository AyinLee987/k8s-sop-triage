"""Synthetic offline observations only. The optional local experiment compiles the real services."""

import copy
import json

import pytest

from experiments.business import refusal as lab
from experiments.business import refusal_analysis as report


def sample(arm):
    shared, r, b = map(int, arm[1:])
    result = []
    for i in range(4):
        slot = 240_000 if i and shared and r else 0
        own = 240_000 if i and b else 0
        total = max(slot, own) if i else 240_000 * r
        result.append(
            {
                "barrier_us": 1000,
                "own_us": own,
                "total_us": total,
                "slot_us": slot,
                "status": 200 if i else 500,
                "http_ms": total // 1000 + 6,
            }
        )
    return result


def trials():
    return {
        "orders": 44,
        "revision": lab.upstream.REVISION,
        "version": 1,
        "trials": [{arm: sample(arm) for arm in lab.ARMS}],
    }


def test_three_identical_http_measurements_reveal_distinct_effects_without_exposing_labels(tmp_path):
    data = trials()
    block = data["trials"][0]
    original = copy.deepcopy(data)
    result = report.compare(data)
    assert original == data
    assert result["orders"] == 44 and result["tasks"] == result["separate"] == 3
    assert result["shortcut_correct"] == 2 and result["review_correct"] == 3
    assert result["first_determined"] == 1 and result["first_wrong"] == 0
    assert result["queries"] == 8 and result["abstained"] == 0
    for task in result["reviews"]:
        base = report._http(block[task["arm"]])
        assert base == {"rejected_ms": 246, "ok_ms": [246] * 3}
        history = task["history"]
        assert history[0]["query"] == "short_refusal"
        assert all(h["verdict"] == "inconclusive" for h in history[:-1])
        assert history[-1]["verdict"] == task["expected"]
        assert task["arm"] not in json.dumps(history)
    file, out = tmp_path / "data.json", tmp_path / "out"
    file.write_text(json.dumps(data), encoding="utf8")
    report.main([str(file), "--out", str(out)])
    assert json.loads((out / "review.json").read_bytes()) == result
    text = (out / "report.md").read_text(encoding="utf8")
    assert "2/3" in text and "3/3" in text and "原本无此等待" in text
    with pytest.raises(FileExistsError):
        report.main([str(file), "--out", str(out)])


def test_masked_and_independent_have_the_same_first_comparison_but_only_one_needs_both():
    block = trials()["trials"][0]
    histories = {}
    for arm in ("G011", "G111"):
        lookup = report._reader(block[arm], report._controls(block, arm))
        base = report._http(block[arm])
        first = report.investigate(base, lookup, budget=1)
        assert first[0]["effect"] == "still_slow" and first[0]["verdict"] == "inconclusive"
        history = report.investigate(base, lookup)
        assert history[:-1] == report.investigate(
            base, lambda k, lookup=lookup: None if k == "slot" else lookup(k)
        )
        for limit in range(5):
            assert report.investigate(base, lookup, budget=limit) == history[:limit]
        histories[arm] = history
    assert histories["G011"][:1] == histories["G111"][:1]
    assert histories["G111"][2]["query"] == "short_both"
    assert histories["G011"][2]["query"] == "slot"


@pytest.mark.parametrize("arm", lab.ARMS)
def test_fixed_lab_checks_all_original_and_control_measurements(arm):
    rows = sample(arm)
    lab.validate(arm, rows)
    for n, row in enumerate(rows):
        for k in row:
            broken = copy.deepcopy(rows)
            broken[n][k] = bool(row[k])
            with pytest.raises(ValueError):
                lab.validate(arm, broken)
    with pytest.raises(ValueError):
        lab.validate(arm, rows[:3])


@pytest.mark.parametrize(
    "case", ["extra", "count", "status", "range", "barrier", "mismatch", "arm", "joint", "revision"]
)
def test_erased_or_misassigned_measurements_prevent_any_score(case):
    data = trials()
    block = data["trials"][0]
    if case == "extra":
        block["G110"][2]["user"] = "hidden"
    elif case == "count":
        data["orders"] -= 4
    elif case == "status":
        block["G010"][0]["status"] = 200
    elif case == "range":
        block["G111"][3]["http_ms"] = 120
    elif case == "barrier":
        block["G000"][0]["barrier_us"] = 90000
    elif case == "mismatch":
        block["G111"][3]["http_ms"] = 238
    elif case == "joint":
        block["G111"][3]["slot_us"] = 0
    elif case == "arm":
        del block["G100"]
    else:
        data["revision"] = "unknown"
    with pytest.raises(ValueError):
        report.compare(data)


def frontend():
    sessions = {k: "s-" + k for k in lab.ROLES}
    rows = []
    for n, session in enumerate(sessions.values()):
        ref = {
            "http.req.path": "/cart/checkout",
            "http.req.method": "POST",
            "http.req.id": f"r-{n}",
            "session": session,
        }
        rows.append(dict(ref, message="request started"))
        rows.append(dict(ref, message="placing order"))
        if n:
            rows.append(dict(ref, message="order placed"))
        else:
            rows.append(
                dict(
                    ref,
                    message="request error",
                    timestamp="2025-01-01T00:00:00.245Z",
                    error="rpc Code(400) cannot process visa_electron credit cards. Only VISA or MasterCard is accepted.",
                )
            )
        rows.append(
            {
                **ref,
                "message": "request complete",
                "timestamp": "2025-01-01T00:00:00.246Z",
                "http.resp.status": 200 if n else 500,
                "http.resp.took_ms": 246,
            }
        )
    return rows, sessions


def test_refusal_requires_same_checkout_identity_phase_and_status():
    rows, sessions = frontend()
    assert lab._frontend(rows, sessions, True) == [
        {"status": r["status"], "http_ms": r["http_ms"]} for r in sample("G111")
    ]
    for field, value in [
        ("http.req.id", "r-2"),
        ("http.req.method", "GET"),
        ("http.req.path", "/cart"),
        ("error", "refusal-like message"),
        ("timestamp", "2025-01-01T00:00:01Z"),
        ("session", "other"),
    ]:
        altered = copy.deepcopy(rows)
        altered[2][field] = value
        with pytest.raises(ValueError):
            lab._frontend(altered, sessions, True)


def test_timing_join_is_by_cohort_and_role_even_if_rows_arrive_out_of_order():
    observations = lab._frontend(*frontend(), True)
    records = [
        {"role": role, "cohort": "trial", "mode": "G111", **{k: row[k] for k in lab.GATE}}
        for role, row in zip(lab.ROLES, sample("G111"), strict=True)
    ][::-1]
    assert lab._gate(records, "trial", observations, "G111") == sample("G111")
    for field, value in [
        ("mode", "H111"),
        ("slot_us", False),
        ("role", records[2]["role"]),
        ("cohort", "other"),
        ("extra", "hidden"),
    ]:
        bad = copy.deepcopy(records)
        bad[0][field] = value
        with pytest.raises(ValueError):
            lab._gate(bad, "trial", observations, "G111")


def test_simulated_payment_and_confirmation_align_with_cart_state():
    rows = []
    for uid in range(1, 5):
        rows.extend(
            [
                {"method": "cartservice.GetCart", "status": "OK", "lines": 1, "session": uid},
                {"method": lab.REFUSAL, "status": "Code(400)" if uid == 1 else "OK", "session": uid},
            ]
        )
        if uid > 1:
            rows.append({"method": "cartservice.EmptyCart", "status": "OK", "session": uid})
            rows.append({"method": "emailservice.SendOrderConfirmation", "status": "OK"})
        rows.append({"method": "cartservice.GetCart", "status": "OK", "lines": int(uid == 1), "session": uid})
    lab._rpc(rows, (1, 2, 3, 4), True)
    for i in range(len(rows)):
        with pytest.raises(ValueError):
            lab._rpc(rows[:i] + rows[i + 1 :], (1, 2, 3, 4), True)
    with pytest.raises(ValueError):
        lab._rpc(rows, (2, 1, 3, 4), True)


def test_no_cross_overlay_and_no_calls_to_build_for_invalid_arguments(tmp_path):
    with pytest.raises(ValueError, match="one checkout"):
        lab.runtime.build(tmp_path, refusal_gate=True, post_order=True)
    with pytest.raises(ValueError):
        lab.verify(tmp_path, 0)
    with pytest.raises(SystemExit):
        lab.main(["--source", str(tmp_path), "--out", str(tmp_path)])
