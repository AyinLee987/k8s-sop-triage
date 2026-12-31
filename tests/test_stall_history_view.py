"""Check the public timeline, both rule boundaries and R441's frozen totals."""

import json

from scripts import stall_history_view as view


def test_rules_use_distinct_intervals_and_inclusive_completion_cutoff():
    m = view.MS
    t = {"call": 0, "sent": 200 * m, "end": 400 * m}
    ticks = [
        [0, 0, 180 * m],
        [100 * m, None, None],
        [190 * m, 190 * m, 350 * m],
        [390 * m, 390 * m, 490 * m],
        [400 * m, 400 * m, 600 * m],
    ]
    fast, skip, early, late = view.probes(ticks, t)
    assert fast["hit"] == [False, False]
    assert skip == {"skip": -300 * m, "busy": True}
    assert early["hit"] == [False, True] and early["overlap"] == 100 * m
    assert late["hit"] == [True, False] and late["overlap"] == 10 * m
    for extra in (0, 1):
        (pulse,) = view.probes([[200 * m, 200 * m, 900 * m + extra]], t)
        assert pulse["hit"] == [not extra, not extra]


def test_formal_timeline_and_redis_counts():
    html = view.render()
    assert html == view.model.DOC.with_suffix(".html").read_text(encoding="utf-8")
    assert "default-src 'none'" in html and "src=" not in html
    content = html.split('id="data" type="application/json">')[1].split("</script>")[0]
    rows = json.loads(content)
    study = view.model.verified()["formal"]
    assert len(rows) == 68
    for i, (r, t) in enumerate(zip(rows, study["calls"], strict=True)):
        raw = study["control_group"]["rows"][i]
        assert r["seq"] == i + 1 and r["arm"] == raw["arm"]
        assert r["call"] < r["hold"] < r["sent"] < r["reply"] < 0
        assert r["sent"] == t["sent"] - t["end"]
        assert r["after"] == [a - t["end"] for a in t["after"]]
        for key in ("100", "1000"):
            probes = study["periods"][i // 4][key]
            series = [
                (a, b)
                for _, a, b in probes
                if a is not None and t["sent"] <= a < t["end"]
            ]
            old = view.model.classify(series, t["end"], 500)
            assert any(p["hit"][0] for p in r[key] if "hit" in p) == (
                old["label"] == "slow"
            )

    for key, counts in [("100", [0, 16]), ("1000", [2, 6])]:
        for mode, total in enumerate(counts):
            hits = [
                r for r in rows if any(p["hit"][mode] for p in r[key] if "hit" in p)
            ]
            assert len(hits) == total and all(r["arm"] == "B" for r in hits)
    sample = rows[12]
    assert sum(p.get("busy", False) for p in sample["100"]) == 4
    early = sample["100"][1]
    assert early["start"] < sample["sent"] < early["end"] < 0
    assert early["hit"] == [False, True]
    assert early["overlap"] == 148_958_593
