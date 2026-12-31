import pytest

from scripts import probe_retention as r


def test_plan_balances_early_and_late_and_reverses():
    data = r.verified()
    codes = list(data["jobs"].values())
    assert len(codes) == 44 and sum(code == "E1" for _, code in codes[:22:2]) == 6
    for k, info in r.p.verified().items():
        names = [a for x, a in codes if x == k]
        assert names in (["E1", "L1", "L2", "E2"], ["L1", "E1", "E2", "L2"])
        assert data["full"][k]["kinds"][: info["kept"]] == info["kinds"]
        assert data["full"][k]["probe"] == info["probe"]
    assert data["early_sign"] == r.s.verified()["seal"]["sign"]


def test_checking_early_bytes_independently_of_the_full_export():
    pages = [
        {"号": i, "工具": "logs", "状态": "returned", "回包": [str(i)]} for i in (1, 2)
    ]

    def info(n):
        d = {
            k: 0
            for k in (
                "available",
                "probe",
                "rows",
                "rules",
                "opened_after_ms",
                "offsets",
                "break_ms",
            )
        }
        d.update(
            total=2,
            kept=n,
            usable=list(range(1, n + 1)),
            kinds=["logs"] * n,
            delivered=r.h.digest([{}, pages[:n]]),
        )
        return d

    packet = {"logs": pages, "intro": {}}
    early = info(1)
    assert r.match(early, info(2), packet)["logs"] == pages[:1]
    pages[0]["回包"] = ["changed"]
    with pytest.raises(ValueError):
        r.match(early, info(2), packet)


def test_reject_late_reference_in_early_arm():
    meta = r.p.verified()
    plan = r.verified()
    k = next(iter(meta))
    ref = max(plan["full"][k]["usable"])
    value = {"suspects": [{"service": "frontend", "ref": ref}]}
    assert (
        r.p.intake.mark(value, r.s.usable(plan["full"][k], "C"))["refs"]["frontend"]
        == ref
    )
    with pytest.raises(ValueError):
        r.p.intake.mark(value, r.s.usable(meta[k], "C"))
