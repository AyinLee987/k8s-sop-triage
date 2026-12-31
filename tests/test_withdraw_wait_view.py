import json

from scripts import withdraw_wait_view as v


def test_missing_response_is_not_a_hold_and_cannot_leak_free_text():
    valid = {"service": "test", "dispatch": "hold", "evidence": "sensitive"}
    p = {"追踪总数": 18, "上下界": [10, 12]}
    rows = v.project(
        {"t": {"前窗": p, "后窗": p}},
        {"t": {"F1": None, "W1": valid, "F2": valid, "W2": valid}},
        {"t": {"service": "test", "fault": "loss"}},
    )
    assert rows[0]["answers"]["F1"] is None
    assert rows[0]["W"][1] == [18, 2, 17]
    assert "sensitive" not in str(rows)


def test_embedded_panel_reproduces_all_arms_and_thresholds():
    saved = v.DOC.read_text(encoding="utf8")
    assert saved == v.render() and "default-src 'none'" in saved
    data, _ = json.JSONDecoder().raw_decode(saved.split("const data=", 1)[1])
    assert len(data) == 13
    score = v.result.verified()["score"]["all"]
    stable = []
    for r in data:
        a = r["answers"]
        assert set(a) == set(v.t.ARMS)
        if all(x and x["service"] == r["target"] for x in a.values()) and all(
            a[k]["dispatch"] == ("send" if k[0] == "F" else "hold") for k in a
        ):
            stable.append(r["id"])
        for (n, x, y), (m, u, z) in zip(r["F"], r["W"], strict=True):
            assert n == m and u <= x <= y <= z
    assert stable == score["stable"]
