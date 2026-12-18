"""Read the public displays independently of the synthetic timings that created them."""

import json
from hashlib import sha256

from log_handoff_case import displays, handoff, history

from triage import decision_drift

HASH = "7da19ac06d8870d396c175b4f825bfa8308a3af490426b7e20d3578e8b750227"


def test_same_complete_displays_despite_reversed_delivery():
    text = handoff()
    assert sha256(text.encode()).hexdigest() == HASH
    h = history()
    for slot, (_, body) in zip((3, 2, 5), displays(), strict=True):
        assert h[slot]["content"].endswith(body) and text.count(body) == 1
    assert text.index("发出 #2 的回包") < text.index("发出 #1 的回包") < text.index("发出 #3 的回包")
    for stop in (2, 5):
        step = decision_drift.pending(h[:stop], compacted=False)
        assert step and "exclusion_log_checks" not in step
    claim = {
        "root_causes": [],
        "not_causes": [
            {"object": s, "why": "日志无错误"} for s in ("frontend", "checkoutservice", "paymentservice")
        ],
    }
    probe = {"role": "assistant", "content": json.dumps(claim, ensure_ascii=False)}
    step = decision_drift.pending([*h, probe], compacted=False)
    assert step["turn"] == 3
    checks = step["exclusion_log_checks"]
    assert [
        (n["service"], n["pages"][0]["issued"], n["pages"][0]["shown"], n["pages"][0]["available"])
        for n in checks
    ] == [("frontend", 1, 80, 5079), ("checkoutservice", 2, 60, 144)]


def test_twenty_pairs_and_what_changed():
    a, b, c = [data.split("\n=", 1)[0].splitlines() for _, data in displays()]
    assert [len(rows) for rows in (a, b, c)] == [80, 60, 20]
    front = {row.split()[2]: int(row.split()[-1][:-2]) for row in a if "checkout 200" in row}
    checkout = {row.split()[2]: int(row.split()[-1][:-2]) for row in b if "PlaceOrder OK" in row}

    def times(rows, event):
        return {row.split()[2]: int(row.split()[0][-3:]) for row in rows if event in row}

    enters = times(b, "PlaceOrder enter")
    sends = times(b, "Charge sent")
    returns = times(b, "PlaceOrder OK")
    payments = times(c, "Charge OK")
    provider = {}
    for row in c:
        _, _, key, _, _, charge, time = row.split()
        cost = int(charge.split("=")[1][:-2])
        provider[key] = int(time.split("=")[1][:-2])
        assert cost - provider[key] == 9 and front[key] - provider[key] == 119
        assert front[key] - checkout[key] == 20
        assert sends[key] - enters[key] == 60 and returns[key] - payments[key] == 30
    assert len(provider) == 20 and provider.keys() == front.keys() == checkout.keys()
    assert sorted(k for k, v in provider.items() if v > 700) == ["r03", "r08", "r12", "r14", "r19"]
    assert set(provider.values()) == {81, 86, 91, 791, 796, 801}
