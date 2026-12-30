"""Fail closed if the synthetic orders, wait placement or call sequence changes."""

import json
from copy import deepcopy

import pytest

from scripts import mail_phase_audit as a


def stream():
    out = []
    for user, arm in sorted(a.cap.fixture.schedule().items()):
        _, _, i, j = user.split("-")
        i, j = int(i), int(j)
        pre, mail, post = (v * 10**6 for v in a.SLEEPS[arm])
        spans = [[10, 0, 0], [pre + 1, pre, 0], [mail + post + 2, mail, post]]
        out.append(
            {
                "stage": i,
                "seq": j,
                "side": a.client.direction(i, j),
                "spans": spans,
                "late_ns": 0,
                "rpc_ns": 600_000_000,
                "bracket": [10, 600_000_000, 10, 10],
                "before_ns": 100,
                "paid_ns": pre + mail + post + 3,
                "tail_ns": post + 2,
            }
        )
    return out


def test_delivery():
    src = stream()
    result = a.analyze(src)
    assert result["thresholds"]["50"]["gate"]["passed"]
    data = a.rows(src)
    assert len(data) == 72
    assert all(set(r) == a.score.FIELDS and "spans" not in r for r in data)
    assert all(r["seq"] >= 2 for r in data)


@pytest.mark.parametrize(
    "problem", ["extra", "short", "late", "sides", "arm", "swap", "get", "type", "rpc"]
)
def test_reject_bad_join(problem):
    src = stream()
    row = next(r for r in src if r["spans"][1][1] > 0)
    if problem == "extra":
        row["extra"] = 0
    if problem == "short":
        src.pop()
    if problem == "late":
        row["late_ns"] = 100_000_001
    if problem == "sides":
        row["side"] = "Z"
    if problem == "arm":
        row["spans"][1][1] -= 1
    if problem == "swap":
        src[3], src[4] = src[4], src[3]
    if problem == "get":
        row["spans"][0][2] = 1
    if problem == "type":
        row["late_ns"] = False
    if problem == "rpc":
        row["rpc_ns"] = 1
    with pytest.raises(ValueError):
        a.analyze(src)


def test_order_key_and_digest():
    markers = [
        ["x", method, 3, 0, 0, "a" * 64 if i == 2 else ""]
        for i, method in enumerate(a.METHODS)
    ]

    def lines(rows):
        return "\n".join(json.dumps(r) for r in rows)

    assert a.observer(lines(markers), [("x", "a" * 64)]) == {"x": [[3, 0, 0]] * 3}
    with pytest.raises(ValueError):
        a.observer(lines(markers), [("x", "b" * 64)])
    with pytest.raises(ValueError):
        a.observer(lines(markers), [("y", "a" * 64)])
    with pytest.raises(ValueError):
        a.observer(lines(markers * 2), [("x", "a" * 64)])
    with pytest.raises(ValueError):
        a.observer(lines(markers[::-1]), [("x", "a" * 64)])


def test_clock_sign_and_same_read():
    src = deepcopy(stream())
    src[4]["tail_ns"] = -1
    assert a.analyze(src)["negative_tail"] == 1
    with pytest.raises(ValueError):
        a.suffix("oldmore", "old")
    assert a.suffix("old\nmore", "old") == "more"


def test_negative_app_interval_keeps_its_slot_and_must_match_clock_jump():
    src = stream()
    src[4]["paid_ns"] = -77_000_000
    with pytest.raises(ValueError):
        a.analyze(src)
    src[4]["bracket"][1] = -76_000_000
    result = a.analyze(src)
    assert result["n"] == 72 and result["negative_paid"] == 1
    assert a.rows(src)[0]["paid_ns"] == -77_000_000
    for method in ("A", "A_prime", "B"):
        assert result["thresholds"]["50"]["overall"][method]["unknown"] >= 1


def test_sealed_replica():
    from scripts import mail_phase_plot as figure

    data = a.check()
    assert figure.render() == figure.FILE.read_text(encoding="utf8")
    assert data["summary"]["negative_paid"] == 1
    (failed,) = [r for r in data["entries"] if r["paid_ns"] < 0]
    assert (failed["stage"], failed["seq"]) == (3, 9)
    assert a.clock_check(failed)["shift_max"] == -1184833116
    tables = data["summary"]["thresholds"]
    assert tables["50"]["gate"]["passed"]
    assert [tables["50"]["overall"][k]["exact"] for k in ("A", "A_prime", "B")] == [
        36,
        24,
        71,
    ]
    assert tables["100"]["overall"]["B"]["unknown"] == 24
    assert tables["50"]["arms"]["E"]["A"]["wrong"] == 12
